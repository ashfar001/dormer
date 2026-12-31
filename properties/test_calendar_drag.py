import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from bookings.models import Booking
from guests.models import Guest, GuestStay

from .availability import LOCKED, bed_states
from .models import Bed, BedLock, Floor, Property, Room


class CalendarBase(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Drag', code='drag')
        self.other = Property.objects.create(name='Other', code='drag-other')
        self.desk = self.staff('drag-desk', StaffProfile.Role.RECEPTIONIST, self.property)
        self.admin = self.staff('drag-admin', StaffProfile.Role.PROPERTY_ADMIN, self.property)
        self.room = Room.objects.create(property=self.property, name='D1', dorm_gender=Room.DormGender.MIXED)
        self.beds = [Bed.objects.create(room=self.room, label=f'A{n}') for n in range(1, 5)]
        self.today = timezone.localdate()
        self.client.force_login(self.desk)

    def staff(self, name, role, property_obj):
        user = User.objects.create_user(name, password='pass12345')
        profile = user.staff_profile
        profile.role, profile.property = role, property_obj
        profile.save()
        return user

    def day(self, offset):
        return self.today + datetime.timedelta(days=offset)

    def dates(self, start, end, *beds):
        return {'beds': [bed.pk for bed in beds], 'start': self.day(start).isoformat(), 'end': self.day(end).isoformat()}

    def lock(self, start, end, *beds, **extra):
        return self.client.post(reverse('properties:add_lock'), {**self.dates(start, end, *beds), **extra})

    def guest(self, name='Anu', mobile='9000000001', gender='female'):
        return Guest.objects.create(name=name, mobile_number=mobile, gender=gender, id_type='passport', id_number=mobile)

    def stay(self, bed, start, end, extra=(), **guest):
        stay = GuestStay.objects.create(
            guest=self.guest(**guest), property=self.property, bed=bed, status=GuestStay.Status.APPROVED,
            check_in_date=self.day(start), checkout_date=self.day(end), room_price=100)
        stay.extra_beds.set(extra)
        for held in (bed, *extra):
            Bed.objects.filter(pk=held.pk).update(status=Bed.Status.OCCUPIED)
        return stay

    def booking(self, start, end, *beds):
        booking = Booking.objects.create(
            property=self.property, guest=self.guest('Booker', '9000000009'), check_in_date=self.day(start),
            checkout_date=self.day(end), guest_count=len(beds))
        booking.beds.set(beds)
        return booking


class BedLockTests(CalendarBase):
    def test_a_lock_blocks_its_nights_only(self):
        self.assertEqual(self.lock(2, 4, self.beds[0], self.beds[1], reason='Paint').status_code, 200)
        self.assertEqual(bed_states(self.property, self.day(2), self.day(3))[self.beds[0].pk]['state'], LOCKED)
        self.assertNotEqual(bed_states(self.property, self.day(4), self.day(5))[self.beds[0].pk]['state'], LOCKED)
        self.assertEqual(self.lock(3, 5, self.beds[0]).status_code, 400)
        self.assertEqual(self.lock(4, 5, self.beds[0]).status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action='bed_lock.created').exists())

    def test_booking_and_extending_respect_a_lock(self):
        self.lock(2, 4, self.beds[0])
        answer = self.client.post(reverse('bookings:quick_booking'), {
            **self.dates(3, 5, self.beds[0]), 'name': 'New', 'mobile': '9111111111', 'gender': 'male'})
        self.assertEqual(answer.status_code, 400)
        self.assertFalse(Booking.objects.exists())
        self.assertFalse(Guest.objects.filter(name='New').exists())
        self.beds[0].refresh_from_db()
        stay = self.stay(self.beds[0], -1, 1)
        self.assertEqual(self.client.post(reverse('reception:move_stay', args=[stay.pk]), self.dates(-1, 3, self.beds[0])).status_code, 400)

    def test_cannot_lock_a_bed_with_a_guest_or_booking_or_the_past(self):
        self.stay(self.beds[0], -1, 2)
        self.booking(3, 5, self.beds[1])
        self.assertEqual(self.lock(1, 3, self.beds[0]).status_code, 400)
        self.assertEqual(self.lock(4, 6, self.beds[1]).status_code, 400)
        self.assertEqual(self.lock(-2, 1, self.beds[2]).status_code, 400)
        self.assertEqual(self.lock(3, 3, self.beds[2]).status_code, 400)
        self.assertEqual(self.client.post(reverse('properties:add_lock'), {'beds': 'x', 'start': '', 'end': ''}).status_code, 400)
        self.assertFalse(BedLock.objects.exists())

    def test_move_and_remove(self):
        self.lock(2, 4, self.beds[0])
        lock = BedLock.objects.get()
        self.assertEqual(self.client.post(reverse('properties:change_lock', args=[lock.pk]), self.dates(3, 6, self.beds[1])).status_code, 200)
        lock.refresh_from_db()
        self.assertEqual((lock.start_date, list(lock.beds.all())), (self.day(3), [self.beds[1]]))
        self.client.post(reverse('properties:delete_lock', args=[lock.pk]))
        self.assertFalse(BedLock.objects.exists())

    def test_other_property_and_other_roles_are_kept_out(self):
        room = Room.objects.create(property=self.other, name='X')
        theirs = Bed.objects.create(room=room, label='1')
        self.assertEqual(self.lock(1, 2, theirs).status_code, 400)
        lock = BedLock.objects.create(property=self.other, start_date=self.day(1), end_date=self.day(2))
        self.assertEqual(self.client.post(reverse('properties:delete_lock', args=[lock.pk])).status_code, 404)
        self.client.force_login(self.staff('drag-acc', StaffProfile.Role.ACCOUNTANT, self.property))
        self.assertNotEqual(self.lock(1, 2, self.beds[0]).status_code, 200)
        self.assertEqual(BedLock.objects.count(), 1)

    def test_lock_is_drawn_on_the_calendar(self):
        self.lock(1, 3, self.beds[0], reason='Paint')
        response = self.client.get(reverse('properties:stay_calendar'))
        self.assertContains(response, f'data-key="l{BedLock.objects.get().pk}"')
        self.assertContains(response, 'Paint')


class QuickBookingTests(CalendarBase):
    def book(self, **extra):
        return self.client.post(reverse('bookings:quick_booking'), {
            **self.dates(1, 3, self.beds[0], self.beds[1]), 'name': 'Ravi', 'mobile': '9222222222', 'gender': 'male', **extra})

    def test_books_the_picked_beds(self):
        self.assertEqual(self.book().status_code, 200)
        booking = Booking.objects.get()
        self.assertEqual((booking.guest_count, booking.beds.count(), booking.guest.name), (2, 2, 'Ravi'))

    def test_known_number_reuses_the_guest_only_with_the_same_name(self):
        known = self.guest('Ravi', '9222222222', 'male')
        self.assertEqual(self.book(name='Someone').status_code, 400)
        self.assertEqual(self.book(name='ravi').status_code, 200)
        self.assertEqual(Booking.objects.get().guest, known)

    def test_needs_a_name_and_beds(self):
        self.assertEqual(self.book(name='').status_code, 400)
        self.assertEqual(self.book(beds=[]).status_code, 400)


class BookingPanelTests(CalendarBase):
    def setUp(self):
        super().setUp()
        self.url = reverse('bookings:add_booking')

    def test_panel_has_the_form_without_menus_and_may_be_framed(self):
        response = self.client.get(self.url, {'panel': 1, 'beds': self.beds[0].pk})
        self.assertContains(response, 'data-booking-form')
        self.assertNotContains(response, 'class="bottom-nav"')
        self.assertNotContains(response, 'data-sidebar-backdrop></div>')
        self.assertEqual(response['X-Frame-Options'], 'SAMEORIGIN')
        self.assertContains(self.client.get(self.url), 'data-sidebar-backdrop></div>')

    def test_saving_in_the_panel_does_not_redirect(self):
        data = {
            'guest_mode': 'new', 'new_guest_name': 'Ravi', 'new_guest_mobile': '9222222222', 'new_guest_gender': 'male',
            'new_guest_nationality': 'India', 'booking_type': 'manual', 'check_in_date': self.day(1), 'checkout_date': self.day(2),
            'guest_count': 1, 'beds': [self.beds[0].pk]}
        self.assertContains(self.client.post(self.url + '?panel=1', data), 'data-panel-done="Ravi is booked."')
        # The bed is taken now, so the form comes back, still as a panel.
        response = self.client.post(self.url + '?panel=1', {**data, 'new_guest_mobile': '9333333333'})
        self.assertContains(response, 'data-booking-form')
        self.assertNotContains(response, 'data-sidebar-backdrop></div>')
        self.assertEqual(Booking.objects.count(), 1)


class MoveTests(CalendarBase):
    def test_booking_moves_to_new_bed_and_dates(self):
        booking = self.booking(1, 3, self.beds[0])
        url = reverse('bookings:move', args=[booking.pk])
        self.assertEqual(self.client.post(url, self.dates(2, 5, self.beds[1])).status_code, 200)
        booking.refresh_from_db()
        self.assertEqual((booking.check_in_date, booking.checkout_date, list(booking.beds.all())), (self.day(2), self.day(5), [self.beds[1]]))
        self.assertEqual(self.client.post(url, self.dates(-2, 5, self.beds[1])).status_code, 400)

    def test_refused_move_changes_nothing(self):
        booking = self.booking(1, 3, self.beds[0])
        self.lock(4, 6, self.beds[0])
        self.assertEqual(self.client.post(reverse('bookings:move', args=[booking.pk]), self.dates(1, 5, self.beds[0])).status_code, 400)
        booking.refresh_from_db()
        self.assertEqual(booking.checkout_date, self.day(3))

    def test_guest_changes_bed_and_stays_longer(self):
        stay = self.stay(self.beds[0], -1, 1)
        url = reverse('reception:move_stay', args=[stay.pk])
        self.assertEqual(self.client.post(url, self.dates(-1, 3, self.beds[2])).status_code, 200)
        stay.refresh_from_db()
        self.assertEqual((stay.bed, stay.checkout_date), (self.beds[2], self.day(3)))
        self.assertEqual(self.client.post(url, self.dates(-1, 2, self.beds[2])).status_code, 400)

    def test_party_is_not_split(self):
        stay = self.stay(self.beds[0], -1, 1, extra=[self.beds[1]])
        answer = self.client.post(reverse('reception:move_stay', args=[stay.pk]), self.dates(-1, 1, self.beds[2], self.beds[1]))
        self.assertEqual(answer.status_code, 400)


class RoomEditorTests(CalendarBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def post(self, view, *args, **data):
        return self.client.post(reverse(f'properties:{view}', args=args), data, HTTP_X_REQUESTED_WITH='fetch')

    def test_add_single_beds_and_double_deckers(self):
        self.assertEqual(self.post('add_beds', self.room.pk, count=1, style='bunk').status_code, 200)
        self.assertEqual(list(self.room.beds.filter(label__startswith='D1-').order_by('label').values_list('tier', flat=True)), ['lower', 'upper'])
        self.assertEqual(self.post('add_beds', self.room.pk, count=99).status_code, 400)

    def test_receptionist_cannot_edit_rooms(self):
        self.client.force_login(self.desk)
        self.assertNotEqual(self.post('add_beds', self.room.pk, count=1).status_code, 200)
        self.assertNotEqual(self.client.get(reverse('properties:layout_data')).status_code, 200)
        self.assertEqual(self.room.beds.count(), 4)

    def test_bed_or_room_in_use_is_not_deleted(self):
        self.booking(3, 5, self.beds[0])
        self.assertEqual(self.post('delete_bed', self.beds[0].pk).status_code, 400)
        self.assertEqual(self.post('delete_room', self.room.pk).status_code, 400)
        self.assertEqual(self.post('delete_bed', self.beds[1].pk).status_code, 200)

    def test_bed_with_a_guest_keeps_its_status(self):
        self.stay(self.beds[0], -1, 0)
        self.assertEqual(self.post('set_bed_status', self.beds[0].pk, status='available').status_code, 400)

    def test_rename_bed_keeps_its_status(self):
        Bed.objects.filter(pk=self.beds[0].pk).update(status=Bed.Status.CLEANING)
        self.assertEqual(self.post('edit_bed', self.beds[0].pk, label='Window').status_code, 200)
        self.beds[0].refresh_from_db()
        self.assertEqual((self.beds[0].label, self.beds[0].status), ('Window', Bed.Status.CLEANING))

    def test_floor_rename_and_delete(self):
        floor = Floor.objects.create(property=self.property, name='Ground')
        self.room.floor = floor
        self.room.save()
        self.assertEqual(self.post('change_floor', floor.pk, name='Lobby').status_code, 200)
        self.assertEqual(self.post('change_floor', floor.pk, delete=1).status_code, 400)
        Room.objects.update(floor=None)
        self.assertEqual(self.post('change_floor', floor.pk, delete=1).status_code, 200)
        self.assertFalse(Floor.objects.exists())
