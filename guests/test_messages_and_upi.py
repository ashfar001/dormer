import datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from bookings.models import Booking
from finance.upi import payment_link, read_amount
from guests import whatsapp
from guests.models import Guest, GuestCheckinSession, GuestStay
from guests.phones import full_digits, same_number
from properties.models import Bed, Property, Room


def message(url):
    return parse_qs(urlsplit(url).query)['text'][0]


class PhoneTests(SimpleTestCase):
    def test_every_way_of_writing_a_number(self):
        for typed in ('9876543210', '98765 43210', '09876543210', '+91 98765 43210', '919876543210', '00919876543210'):
            self.assertEqual(full_digits(typed), '919876543210', typed)
        self.assertEqual(full_digits('+44 7700 900123'), '447700900123')
        for bad in ('', None, '12345', 'front desk'):
            self.assertEqual(full_digits(bad), '')


class UpiLinkTests(SimpleTestCase):
    def test_link(self):
        link = payment_link('dormer@okaxis', 'Dormer & Co', Decimal('2250'), 'G-1')
        self.assertEqual(link, 'upi://pay?pa=dormer@okaxis&pn=Dormer%20%26%20Co&am=2250.00&cu=INR&tn=G-1')

    def test_amounts_that_cannot_be_asked_for(self):
        for bad in ('', 'abc', '0', '-5', 'NaN', 'Infinity', '1e30', '0.001'):
            self.assertIsNone(read_amount(bad), bad)
        self.assertEqual(read_amount('10.5'), Decimal('10.50'))


class DeskTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.property = Property.objects.create(name='Dormer Kochi', code='kochi', upi_id='dormer@okaxis', address='MG Road\nKochi')
        self.other = Property.objects.create(name='Other', code='other', upi_id='other@okaxis')
        self.room = Room.objects.create(property=self.property, name='R', dorm_gender='mixed')
        self.bed = Bed.objects.create(room=self.room, label='B1')
        self.guest = Guest.objects.create(name='Asha', mobile_number='9876543210', gender='female')
        self.desk = self.staff('desk', StaffProfile.Role.RECEPTIONIST)
        self.client.force_login(self.desk)

    def staff(self, name, role):
        user = get_user_model().objects.create_user(name, password='x')
        user.staff_profile.role, user.staff_profile.property = role, self.property
        user.staff_profile.save()
        return user

    def stay(self, leaves_in=2, **extra):
        return GuestStay.objects.create(**{
            'guest': self.guest, 'property': self.property, 'bed': self.bed, 'room_price': 500,
            'check_in_date': self.today - datetime.timedelta(days=3),
            'checkout_date': self.today + datetime.timedelta(days=leaves_in),
            'status': GuestStay.Status.APPROVED, 'approved_at': timezone.now(), 'purpose_of_visit': 'x', **extra})

    def booking(self, **extra):
        booking = Booking.objects.create(**{
            'property': self.property, 'guest': self.guest, 'check_in_date': self.today,
            'checkout_date': self.today + datetime.timedelta(days=2), 'price': 500, **extra})
        booking.beds.set([self.bed])
        return booking

    # ── WhatsApp ──
    def test_confirmation_has_the_booking_and_the_checkin_link(self):
        url = whatsapp.booking_url(self.booking(), 'https://pms.example/')
        self.assertTrue(url.startswith('https://wa.me/919876543210?text='))
        text = message(url)
        for part in ('Asha', 'Dormer Kochi', '(2 nights)', '₹500 per night', 'MG Road Kochi', 'https://pms.example/qr/kochi/'):
            self.assertIn(part, text)

    def test_the_first_message_fits_the_day(self):
        first = lambda stay, owed: whatsapp.stay_messages(stay, Decimal(owed))[0]
        self.assertEqual(first(self.stay(), '2250')['label'], 'Balance reminder')
        self.assertIn('₹2,250. You can pay by UPI to dormer@okaxis', message(first(self.stay(), '2250')['url']))
        leaving = first(self.stay(leaves_in=0), '100.50')
        self.assertEqual(leaving['label'], 'Checkout reminder')
        self.assertIn('₹100.50', message(leaving['url']))
        self.assertIn('was booked until', message(first(self.stay(leaves_in=-1), '0')['url']))
        self.assertEqual(first(self.stay(status=GuestStay.Status.CHECKED_OUT), '0')['label'], 'Thank you')

    def test_no_balance_is_named_before_the_price_is_known(self):
        messages = whatsapp.stay_messages(self.stay(room_price=None, booking_source='other'), Decimal('80'))
        self.assertFalse([m for m in messages if 'balance' in message(m['url'])])

    def test_no_button_without_a_usable_number(self):
        self.guest.mobile_number = ''
        self.guest.save()
        self.assertEqual(whatsapp.stay_messages(self.stay(), Decimal('10')), [])
        self.assertEqual(whatsapp.booking_url(self.booking(), ''), '')

    def test_buttons_are_on_the_pages(self):
        stay = self.stay(leaves_in=0)
        self.booking(check_in_date=self.today + datetime.timedelta(days=5), checkout_date=self.today + datetime.timedelta(days=6))
        for page in (reverse('reception:active_stays'), reverse('reception:dashboard'), reverse('bookings:dashboard'),
                     reverse('reception:stay_detail', args=[stay.pk]), reverse('properties:stay_calendar')):
            self.assertContains(self.client.get(page), 'https://wa.me/919876543210?text=', msg_prefix=page)

    # ── UPI ──
    def qr(self, place, amount='100'):
        return self.client.get(reverse('finance:upi_qr', args=[place.pk]), {'amount': amount})

    def test_qr_picture(self):
        response = self.qr(self.property)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertEqual(response['Cache-Control'], 'no-store')
        self.assertTrue(response.content.startswith(b'\x89PNG'))
        self.assertEqual(self.qr(self.property, '0').status_code, 400)

    def test_qr_only_for_the_own_property_with_a_upi_id(self):
        self.assertEqual(self.qr(self.other).status_code, 404)
        Property.objects.update(upi_id='')
        self.assertEqual(self.qr(self.property).status_code, 404)

    def test_qr_is_offered_where_money_is_taken(self):
        stay = self.stay()
        page = self.client.get(reverse('reception:stay_detail', args=[stay.pk]))
        self.assertContains(page, 'data-upi-qr=', count=2)
        self.assertContains(self.client.get(reverse('inventory:guest_purchase')), 'data-upi-qr=')
        self.client.force_login(self.staff('books', StaffProfile.Role.ACCOUNTANT))
        self.assertContains(self.client.get(reverse('finance:add_payment')), 'data-upi-qr=')
        self.assertEqual(self.qr(self.property).status_code, 200)

    def test_only_admins_are_told_to_add_a_upi_id(self):
        Property.objects.update(upi_id='')
        page = reverse('reception:stay_detail', args=[self.stay().pk])
        self.assertNotContains(self.client.get(page), 'Add your UPI ID')
        self.client.force_login(self.staff('owner', StaffProfile.Role.PROPERTY_ADMIN))
        self.assertContains(self.client.get(page), 'Add your UPI ID')

    def test_upi_id_is_checked_and_a_change_is_logged(self):
        url = reverse('properties:edit_property', args=[self.property.pk])
        data = {'name': 'Dormer Kochi', 'upi_id': 'thief@okaxis'}
        self.assertEqual(self.client.post(url, data).status_code, 403)
        self.client.force_login(self.staff('owner', StaffProfile.Role.PROPERTY_ADMIN))
        self.client.post(url, {**data, 'upi_id': 'not a upi id'})
        self.property.refresh_from_db()
        self.assertEqual(self.property.upi_id, 'dormer@okaxis')
        self.client.post(url, {**data, 'upi_id': 'new.id@ybl'})
        self.property.refresh_from_db()
        self.assertEqual(self.property.upi_id, 'new.id@ybl')
        log = AuditLog.objects.filter(action='properties.property_updated').latest('pk')
        self.assertEqual(log.metadata['upi_id'], {'from': 'dormer@okaxis', 'to': 'new.id@ybl'})

    # ── The check-in link finds the booking ──
    def test_checkin_link_finds_the_guest_and_booking_typed_without_country_code(self):
        booking = self.booking()
        session = GuestCheckinSession.objects.create(
            mobile_number='+919876543210', property=self.property, otp_verified=True,
            expires_at=GuestCheckinSession.new_expiry(), status=GuestCheckinSession.Status.OTP_VERIFIED)
        self.client.logout()
        browser = self.client.session
        browser['guest_checkin_session_pk'] = session.pk
        browser.save()
        initial = self.client.get(reverse('guests:details')).context['form'].initial
        self.assertEqual((initial['name'], initial['checkout_date']), ('Asha', booking.checkout_date))
        self.client.post(reverse('guests:details'), {
            'name': 'Asha', 'mobile_number': '+919876543210', 'address': 'Kochi', 'guest_type': 'national',
            'gender': 'female', 'id_type': 'Aadhaar Card', 'check_in_date': booking.check_in_date,
            'checkout_date': booking.checkout_date, 'guest_count': 1, 'purpose_of_visit': 'Tourism'})
        session.refresh_from_db()
        self.assertEqual((session.booking, session.guest), (booking, self.guest))
        self.assertEqual(Guest.objects.count(), 1)

    def test_same_number_never_matches_blank(self):
        Guest.objects.create(name='No phone', mobile_number='', gender='male')
        self.assertFalse(Guest.objects.filter(same_number('')).exists())
