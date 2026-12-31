import threading
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from guests.models import Guest, GuestCheckinSession, GuestStay
from guests.services import approve_checkin, change_room, checkout_stay, extend_stay
from properties.availability import states_for_beds
from properties.models import Bed, Property, Room

from .models import Booking
from .services import assign_beds, cancel_booking, mark_booking_no_show, start_checkin_from_booking


class BedCase:
    def setUp(self):
        self.today = timezone.localdate()
        self.property = Property.objects.create(name='Beds', code='beds')
        self.room = Room.objects.create(property=self.property, name='M1')
        self.beds = [Bed.objects.create(room=self.room, label=f'A{i}') for i in range(1, 5)]
        self.user = get_user_model().objects.create_user(username='bedsdesk', password='pass12345')
        self.user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.user.staff_profile.property = self.property
        self.user.staff_profile.save()

    def guest(self, name='Guest', gender='male'):
        return Guest.objects.create(name=name, mobile_number=str(7000000000 + Guest.objects.count()), address='x',
                                    nationality='India', gender=gender)

    def booking(self, start=0, nights=2, count=1, beds=None, guest=None):
        booking = Booking.objects.create(
            property=self.property, guest=guest or self.guest(), guest_count=count, price=500,
            check_in_date=self.today + timedelta(days=start), checkout_date=self.today + timedelta(days=start + nights))
        if beds:
            assign_beds(booking, [bed.pk for bed in beds], self.user)
        return booking

    def pending_checkin(self, nights=2, count=1, gender='male'):
        guest = self.guest('Walk In', gender)
        session = GuestCheckinSession.objects.create(
            mobile_number=guest.mobile_number, otp_verified=True, property=self.property, guest=guest,
            expires_at=GuestCheckinSession.new_expiry(), status=GuestCheckinSession.Status.PENDING_RECEPTION)
        GuestStay.objects.create(guest=guest, property=self.property, session=session, check_in_date=self.today,
                                 checkout_date=self.today + timedelta(days=nights), guest_count=count, purpose_of_visit='x')
        return session

    def approve(self, session, *beds):
        return approve_checkin(session, beds[0].pk, self.user, room_price=500, extra_bed_ids=[b.pk for b in beds[1:]])


class AssignBedsTests(BedCase, TestCase):
    def test_overlap_refused_and_back_to_back_allowed(self):
        self.booking(start=2, nights=3, beds=self.beds[:1])
        clash = self.booking(start=4, nights=2)
        with self.assertRaisesMessage(ValidationError, 'Bed M1 / A1 is already booked'):
            assign_beds(clash, [self.beds[0].pk], self.user)
        self.assertEqual(clash.beds.count(), 0)
        self.booking(start=5, nights=1, beds=self.beds[:1])
        self.booking(start=1, nights=1, beds=self.beds[:1])

    def test_one_bed_per_guest_or_none(self):
        booking = self.booking(count=3)
        with self.assertRaises(ValidationError):
            assign_beds(booking, [b.pk for b in self.beds[:2]], self.user)
        assign_beds(booking, [b.pk for b in self.beds[:3]], self.user)
        booking.refresh_from_db()
        self.assertEqual(booking.room, self.room)
        assign_beds(booking, [], self.user)
        self.assertEqual(booking.beds.count(), 0)

    def test_gender_and_property_rules(self):
        female = Room.objects.create(property=self.property, name='F1', dorm_gender='female')
        bed = Bed.objects.create(room=female, label='F1')
        with self.assertRaisesMessage(ValidationError, 'female dorm'):
            assign_beds(self.booking(), [bed.pk], self.user)
        other = Room.objects.create(property=Property.objects.create(name='O', code='o'), name='X')
        with self.assertRaises(ValidationError):
            assign_beds(self.booking(), [Bed.objects.create(room=other, label='1').pk], self.user)

    def test_cancel_and_no_show_release_beds(self):
        for release in (cancel_booking, mark_booking_no_show):
            release(self.booking(beds=self.beds[:1]), self.user)
            assign_beds(probe := self.booking(), [self.beds[0].pk], self.user)
            cancel_booking(probe, self.user)
        with self.assertRaises(ValidationError):
            assign_beds(probe, [self.beds[1].pk], self.user)

    def test_physical_status(self):
        def state(start):
            return states_for_beds([self.beds[0]], self.today + timedelta(days=start), self.today + timedelta(days=start + 1))[self.beds[0].pk]['state']
        for status, now, later in (('maintenance',) * 3, ('blocked',) * 3, ('occupied', 'occupied', 'free'),
                                   ('reserved', 'held', 'free'), ('cleaning', 'cleaning', 'cleaning')):
            self.beds[0].status = status
            self.beds[0].save()
            self.assertEqual((state(0), state(3)), (now, later), status)

    def test_overdue_guest_still_holds_bed_today(self):
        stay = self.approve(self.pending_checkin(), self.beds[0])
        GuestStay.objects.filter(pk=stay.pk).update(
            check_in_date=self.today - timedelta(days=4), checkout_date=self.today - timedelta(days=1))
        with self.assertRaises(ValidationError):
            assign_beds(self.booking(), [self.beds[0].pk], self.user)
        assign_beds(self.booking(start=1), [self.beds[0].pk], self.user)


class StaysRespectBookingsTests(BedCase, TestCase):
    def test_walk_in_cannot_take_a_booked_bed(self):
        self.booking(start=1, beds=[self.beds[1]])
        session = self.pending_checkin(nights=2, count=2)
        with self.assertRaisesMessage(ValidationError, 'already booked'):
            self.approve(session, self.beds[0], self.beds[1])
        self.approve(session, self.beds[0], self.beds[2])

    def test_room_change_and_extension(self):
        self.booking(start=1, beds=[self.beds[1]])
        self.booking(start=3, beds=[self.beds[0]])
        stay = self.approve(self.pending_checkin(nights=2), self.beds[0])
        with self.assertRaises(ValidationError):
            change_room(stay, self.beds[1].pk, self.user)
        extend_stay(stay, self.today + timedelta(days=3), self.user)
        with self.assertRaises(ValidationError):
            extend_stay(stay, self.today + timedelta(days=4), self.user)

    def test_room_change_map_does_not_offer_the_guests_own_beds(self):
        stay = self.approve(self.pending_checkin(count=2), *self.beds[:2])
        self.client.force_login(self.user)
        data = self.client.get(reverse('properties:map_data'), {'stay': stay.pk, 'purpose': 'checkin'}).json()
        free = [bed['id'] for bed in data['floors'][0]['rooms'][0]['beds'] if bed['selectable']]
        self.assertEqual(free, [bed.pk for bed in self.beds[2:]])

    def test_extra_beds_count_for_extension(self):
        self.booking(start=2, beds=[self.beds[1]])
        stay = self.approve(self.pending_checkin(nights=2, count=2), *self.beds[:2])
        with self.assertRaises(ValidationError):
            extend_stay(stay, self.today + timedelta(days=3), self.user)

    def test_checkin_from_booking_uses_its_beds(self):
        booking = self.booking(count=2, beds=self.beds[:2])
        session = start_checkin_from_booking(booking, self.user)
        self.client.force_login(self.user)
        page = self.client.get(reverse('reception:checkin_detail', args=[session.pk]))
        self.assertCountEqual(page.context['preselected_bed_ids'], [b.pk for b in self.beds[:2]])
        stay = self.approve(session, *self.beds[:2])
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CHECKED_IN)
        with self.assertRaises(ValidationError):
            assign_beds(self.booking(), [self.beds[1].pk], self.user)
        checkout_stay(stay, self.user, {'bed_status': 'available', 'payment_status': 'paid', 'room_price': 500})
        assign_beds(self.booking(), [self.beds[1].pk], self.user)


class BookingScreenTests(BedCase, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def post(self, beds, **extra):
        return self.client.post(reverse('bookings:add_booking'), {
            'guest_mode': 'new', 'new_guest_name': 'New', 'new_guest_mobile': '8888888888', 'new_guest_gender': 'male',
            'new_guest_nationality': 'India', 'booking_type': 'manual', 'check_in_date': self.today,
            'checkout_date': self.today + timedelta(days=2), 'guest_count': 2, 'beds': [b.pk for b in beds], **extra})

    def test_create_with_beds(self):
        self.assertRedirects(self.post(self.beds[:2]), reverse('bookings:dashboard'))
        self.assertEqual(Booking.objects.get().beds.count(), 2)
        self.assertContains(self.client.get(reverse('bookings:dashboard')), 'M1 / A2')

    def test_wrong_number_refused_and_none_allowed(self):
        self.assertEqual(self.post(self.beds[:1]).status_code, 200)
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(self.post([]).status_code, 302)
        self.assertContains(self.client.get(reverse('bookings:dashboard')), 'Beds pending')

    def test_clash_keeps_the_form_and_saves_nothing(self):
        self.booking(beds=self.beds[:1])
        response = self.post(self.beds[:2])
        self.assertContains(response, 'already booked')
        self.assertContains(response, '8888888888')
        self.assertEqual(Booking.objects.count(), 1)
        self.assertFalse(Guest.objects.filter(mobile_number='8888888888').exists())

    def test_prefilled_from_room_map(self):
        response = self.client.get(reverse('bookings:add_booking'), {
            'beds': f'{self.beds[0].pk},{self.beds[1].pk},x', 'check_in': '2027-01-05', 'checkout': 'bad'})
        self.assertEqual(response.context['selected_bed_ids'], [self.beds[0].pk, self.beds[1].pk])
        self.assertContains(response, 'value="2027-01-05"')

    def test_assign_beds_page(self):
        booking = self.booking()
        url = reverse('bookings:assign_beds', args=[booking.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {'beds': [self.beds[0].pk]})
        self.assertEqual(booking.beds.get(), self.beds[0])
        cancel_booking(booking, self.user)
        self.assertRedirects(self.client.post(url, {'beds': [self.beds[1].pk]}), reverse('bookings:dashboard'))
        self.assertEqual(booking.beds.get(), self.beds[0])


class SimultaneousBookingTests(BedCase, TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_only_one_of_many_wins_the_bed(self):
        bookings = [self.booking(count=2) for _ in range(6)]
        barrier = threading.Barrier(len(bookings))
        results = []

        def run(booking, bed_ids):
            try:
                barrier.wait()
                assign_beds(booking, bed_ids, self.user)
                results.append('won')
            except ValidationError:
                results.append('refused')
            except Exception as exc:  # deadlock, locking error, …
                results.append(repr(exc))
            finally:
                connections.close_all()

        ids = [self.beds[0].pk, self.beds[1].pk]
        threads = [threading.Thread(target=run, args=(b, ids if i % 2 else ids[::-1])) for i, b in enumerate(bookings)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), ['refused'] * 5 + ['won'], connection.vendor)
        self.assertEqual(Booking.objects.filter(beds=self.beds[0]).count(), 1)
