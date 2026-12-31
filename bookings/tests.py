from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from guests.models import Guest, GuestCheckinSession, GuestStay
from properties.models import Property, Room

from .models import Booking
from .services import cancel_booking, mark_booking_no_show, start_checkin_from_booking


class BookingModelTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='booking-test')
        self.room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)

    def test_clean_rejects_checkout_before_checkin(self):
        booking = Booking(
            property=self.property,
            check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() - timedelta(days=1),
        )
        with self.assertRaises(ValidationError):
            booking.full_clean()

    def test_clean_rejects_room_from_another_property(self):
        other_property = Property.objects.create(name='Other', code='booking-test-other')
        other_room = Room.objects.create(property=other_property, name='X1', dorm_gender=Room.DormGender.MIXED)
        booking = Booking(
            property=self.property,
            room=other_room,
            check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=1),
        )
        with self.assertRaises(ValidationError):
            booking.full_clean()


class BookingLifecycleTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='booking-lifecycle')
        self.user = get_user_model().objects.create_user(username='desk', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.user.staff_profile.save()
        self.guest = Guest.objects.create(
            name='Booked Guest',
            mobile_number='7777777777',
            address='Test',
            nationality='Indian',
            id_type='Passport',
            id_number='B123',
        )
        self.booking = Booking.objects.create(
            property=self.property,
            guest=self.guest,
            booking_type=Booking.BookingType.WEBSITE,
            check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=2),
            guest_count=1,
            price=1200,
        )

    def test_start_checkin_creates_session_and_stay(self):
        session = start_checkin_from_booking(self.booking, self.user)
        self.assertEqual(session.guest, self.guest)
        self.assertEqual(session.booking, self.booking)
        self.assertTrue(session.otp_verified)
        stay = GuestStay.objects.get(session=session)
        self.assertEqual(stay.room_price, 1200)
        self.assertEqual(stay.checkout_date, self.booking.checkout_date)

    def test_start_checkin_twice_resumes_same_session(self):
        first = start_checkin_from_booking(self.booking, self.user)
        second = start_checkin_from_booking(self.booking, self.user)
        self.assertEqual(first.pk, second.pk)

    def test_start_checkin_without_guest_is_blocked(self):
        self.booking.guest = None
        self.booking.save()
        with self.assertRaises(ValidationError):
            start_checkin_from_booking(self.booking, self.user)

    def test_cancel_booking_sets_status_and_audits(self):
        cancel_booking(self.booking, self.user, 'Guest called to cancel')
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)
        self.assertTrue(AuditLog.objects.filter(action='booking.cancelled').exists())

    def test_cannot_cancel_already_cancelled_booking(self):
        cancel_booking(self.booking, self.user)
        with self.assertRaises(ValidationError):
            cancel_booking(self.booking, self.user)

    def test_mark_no_show_sets_status(self):
        mark_booking_no_show(self.booking, self.user)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.NO_SHOW)

    def test_start_checkin_view_redirects_to_checkin_detail(self):
        self.client.login(username='desk', password='pass12345')
        response = self.client.post(reverse('bookings:start_checkin', args=[self.booking.pk]))
        session = GuestCheckinSession.objects.get(booking=self.booking)
        self.assertRedirects(response, reverse('reception:checkin_detail', args=[session.pk]) + '?bed=1')

    def test_dashboard_renders(self):
        self.client.login(username='desk', password='pass12345')
        response = self.client.get(reverse('bookings:dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Booked Guest')


class NewBookingGuestTests(TestCase):
    """The New Booking form can register a brand-new guest inline."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='booking-new-guest')
        self.room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        self.user = get_user_model().objects.create_user(username='desk2', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.user.staff_profile.save()
        self.existing = Guest.objects.create(
            name='Returning Guest', mobile_number='9000000001', address='Test',
            nationality='India', id_type='Passport', id_number='R1',
        )
        self.client.login(username='desk2', password='pass12345')

    def _post(self, **extra):
        data = {
            'room': self.room.pk,
            'booking_type': Booking.BookingType.WALK_IN,
            'check_in_date': timezone.localdate() + timedelta(days=1),
            'checkout_date': timezone.localdate() + timedelta(days=3),
            'guest_count': 1,
            'price': '500',
            'notes': '',
            **extra,
        }
        return self.client.post(reverse('bookings:add_booking'), data)

    def test_existing_guest_booking_still_works(self):
        response = self._post(guest_mode='existing', guest=self.existing.pk)
        self.assertRedirects(response, reverse('bookings:dashboard'))
        self.assertEqual(Booking.objects.get().guest, self.existing)

    def test_new_guest_is_registered_with_the_booking(self):
        response = self._post(
            guest_mode='new', guest=self.existing.pk,  # ignored in "new" mode
            new_guest_name='Priya Nair', new_guest_mobile='9000000002',
            new_guest_gender=Guest.Gender.FEMALE, new_guest_nationality='France',
        )
        self.assertRedirects(response, reverse('bookings:dashboard'))
        booking = Booking.objects.get()
        guest = booking.guest
        self.assertEqual(guest.name, 'Priya Nair')
        self.assertEqual(guest.mobile_number, '9000000002')
        self.assertEqual(guest.gender, Guest.Gender.FEMALE)
        self.assertTrue(guest.is_foreign_national)
        self.assertEqual(len(guest.ticket_code), 6)

    def test_new_guest_needs_name_and_mobile(self):
        response = self._post(guest_mode='new', new_guest_name='', new_guest_mobile='')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Booking.objects.exists())
        self.assertContains(response, 'Enter the guest')

    def test_new_guest_with_an_existing_mobile_is_rejected(self):
        response = self._post(guest_mode='new', new_guest_name='Someone', new_guest_mobile='9000000001')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(Guest.objects.count(), 1)
        self.assertContains(response, 'already registered')

    def test_form_page_offers_both_guest_options(self):
        response = self.client.get(reverse('bookings:add_booking'))
        self.assertContains(response, 'data-suggest')          # known guests while typing
        self.assertContains(response, 'Name not known yet')
        self.assertEqual(response.context['form']['check_in_date'].value(), timezone.localdate().isoformat())

    def test_known_name_and_number_reuse_the_guest(self):
        self._post(guest_mode='new', new_guest_name='returning guest', new_guest_mobile='+91 90000 00001')
        self.assertEqual(Booking.objects.get().guest, self.existing)
        self.assertEqual(Guest.objects.count(), 1)
