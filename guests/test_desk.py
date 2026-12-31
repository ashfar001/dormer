"""The receptionist's day: today's lists, finding a guest, and the bed step."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from bookings.models import Booking
from properties.models import Bed, Property, Room

from .models import Guest, GuestCheckinSession, GuestFlag, GuestStay


class DeskTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.property = Property.objects.create(name='Dormer', code='desk-today')
        self.other = Property.objects.create(name='Elsewhere', code='desk-other')
        room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        self.beds = [Bed.objects.create(room=room, label=f'A{n}') for n in range(1, 5)]
        self.user = get_user_model().objects.create_user(username='front', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.user.staff_profile.save()
        self.guest = self.make_guest('Asha Kumar', '98765 43210')
        self.client.force_login(self.user)

    def make_guest(self, name, mobile, **extra):
        return Guest.objects.create(**{
            'name': name, 'mobile_number': mobile, 'address': 'Kochi', 'nationality': 'India',
            'id_type': 'Passport', 'id_number': '', **extra})

    def stay(self, bed, leaves_in, guest=None, **extra):
        return GuestStay.objects.create(**{
            'guest': guest or self.guest, 'property': self.property, 'bed': bed, 'status': 'approved', 'room_price': 500,
            'check_in_date': self.today - timedelta(days=3), 'checkout_date': self.today + timedelta(days=leaves_in), **extra})

    def booking(self, arrives_in, nights=2, **extra):
        start = self.today + timedelta(days=arrives_in)
        return Booking.objects.create(**{
            'property': self.property, 'guest': self.guest, 'check_in_date': start,
            'checkout_date': start + timedelta(days=nights), 'price': 450, **extra})

    def details(self, **extra):
        return {'name': 'Asha Kumar', 'mobile_number': '98765 43210', 'address': 'Kochi', 'guest_type': 'national',
                'gender': 'male', 'id_type': 'Passport', 'id_number': '', 'check_in_date': self.today,
                'checkout_date': self.today + timedelta(days=2), 'guest_count': 1, 'purpose_of_visit': 'Tourism', **extra}

    # ── Today ──
    def test_the_same_people_on_home_and_reception(self):
        overdue, leaving = self.stay(self.beds[0], -1), self.stay(self.beds[1], 0)
        self.stay(self.beds[2], 1)
        late, today = self.booking(-1), self.booking(0, guest=None)
        self.booking(1)
        self.booking(-3)  # its nights are over
        self.booking(0, property=self.other)
        for url in (reverse('core:home'), reverse('reception:dashboard')):
            page = self.client.get(url)
            desk = page.context['desk']
            self.assertEqual({stay.pk for stay in desk['leaving']}, {overdue.pk, leaving.pk})
            self.assertEqual(desk['overdue_count'], 1)
            self.assertEqual([booking.pk for booking in desk['arriving']], [late.pk, today.pk])
            self.assertContains(page, '1 night late')
            self.assertContains(page, 'owes ₹1000.00 + late nights')
            self.assertContains(page, reverse('bookings:start_checkin', args=[late.pk]))
            self.assertContains(page, f'?booking_id={today.pk}')  # the guest's name is asked first

    def test_a_started_checkin_waits_instead_of_arriving(self):
        booking = self.booking(0)
        self.client.post(reverse('bookings:start_checkin', args=[booking.pk]))
        desk = self.client.get(reverse('reception:dashboard')).context['desk']
        self.assertEqual((desk['waiting_count'], desk['arriving_count']), (1, 0))

    def test_other_staff_do_not_get_the_desk(self):
        self.user.staff_profile.role = StaffProfile.Role.STAFF
        self.user.staff_profile.save()
        page = self.client.get(reverse('core:home'))
        self.assertIsNone(page.context['desk'])
        self.assertNotContains(page, 'desk-actions')

    # ── Finding a guest ──
    def test_search_shows_todays_arrivals_before_anything_is_typed(self):
        self.booking(0)
        self.assertContains(self.client.get(reverse('reception:start_desk_checkin')), 'Asha Kumar')

    def test_search_finds_a_number_however_it_is_typed(self):
        self.booking(5)  # known only from a booking
        page = self.client.get(reverse('reception:start_desk_checkin'), {'q': '9876543210'})
        self.assertEqual(list(page.context['guests']), [self.guest])

    def test_typed_text_is_carried_into_the_new_guest_form(self):
        page = self.client.get(reverse('reception:start_desk_checkin'), {'q': 'Ravi & Co'})
        self.assertContains(page, '?name=Ravi+%26+Co')
        form = self.client.get(reverse('reception:desk_checkin_details'), {'mobile': '9000000009'}).context['form']
        self.assertEqual(form['mobile_number'].value(), '9000000009')

    def test_guest_lookup_is_scoped(self):
        self.booking(1)
        elsewhere = self.make_guest('Asha Elsewhere', '9000000000')
        self.booking(1, property=self.other, guest=elsewhere)
        url = reverse('reception:guest_lookup')
        self.assertEqual([g['id'] for g in self.client.get(url, {'q': 'asha'}).json()['guests']], [self.guest.pk])
        self.assertEqual(self.client.get(url, {'q': 'as'}).json()['guests'], [])
        self.client.logout()
        self.assertEqual(self.client.get(url, {'q': 'asha'}).status_code, 302)

    # ── Details ──
    def test_adding_an_id_keeps_the_chosen_guest(self):
        self.stay(self.beds[0], 1)
        self.client.post(reverse('reception:desk_checkin_details') + f'?guest_id={self.guest.pk}',
                         self.details(id_number='P77', mobile_number='9111111111'))
        self.assertEqual(Guest.objects.count(), 1)
        self.guest.refresh_from_db()
        self.assertEqual((self.guest.id_number, self.guest.mobile_number), ('P77', '9111111111'))

    def test_same_person_typed_again_is_not_registered_twice(self):
        Guest.objects.filter(pk=self.guest.pk).update(id_number='P1')
        self.client.post(reverse('reception:desk_checkin_details'), self.details(mobile_number='+919876543210'))
        self.assertEqual(Guest.objects.get().id_number, 'P1')

    def test_family_sharing_a_number_stays_two_guests(self):
        self.client.post(reverse('reception:desk_checkin_details'), self.details(name='Binu Kumar'))
        self.assertEqual(set(Guest.objects.values_list('name', flat=True)), {'Asha Kumar', 'Binu Kumar'})

    def test_a_booking_without_a_guest_gets_the_name(self):
        booking = self.booking(0, guest=None)
        self.client.post(reverse('reception:desk_checkin_details') + f'?booking_id={booking.pk}', self.details())
        booking.refresh_from_db()
        self.assertEqual(booking.guest, self.guest)
        self.assertEqual(GuestCheckinSession.objects.get().room_price, 450)

    # ── The bed ──
    def start(self):
        response = self.client.post(reverse('reception:desk_checkin_details'), self.details())
        return GuestCheckinSession.objects.get(), response.url

    def test_bed_step_opens_by_itself_unless_the_guest_is_flagged(self):
        session, url = self.start()
        self.assertContains(self.client.get(url), 'data-open="1"')
        self.assertNotContains(self.client.get(url.split('?')[0]), 'data-open="1"')
        GuestFlag.objects.create(guest=self.guest, flag_type='blacklisted', notes='Damage')
        self.assertNotContains(self.client.get(url), 'data-open="1"')

    def test_refused_approval_keeps_what_was_typed(self):
        session, url = self.start()
        plain = url.split('?')[0]
        response = self.client.post(reverse('reception:approve', args=[session.pk]), {
            'booking_source': 'walk_in', 'booking_source_other': '', 'room_price': '', 'bed': self.beds[1].pk,
            'payment_status': 'paid', 'payment_method': 'upi', 'notes': 'Late bus'})
        self.assertRedirects(response, plain, fetch_redirect_response=False)
        page = self.client.get(plain)
        self.assertContains(page, 'data-open="1"')
        self.assertContains(page, 'Late bus')
        self.assertContains(page, 'Room price is required for walk-in guests.', count=2)  # the note and the open box
        self.assertEqual(page.context['preselected_bed_ids'], [self.beds[1].pk])
        self.assertEqual(page.context['approval_form']['payment_method'].value(), 'upi')
        self.assertNotContains(self.client.get(plain), 'Late bus')

    def test_usual_prices_are_offered(self):
        self.stay(self.beds[0], 1)
        _, url = self.start()
        self.assertContains(self.client.get(url), '<button type="button" value="500">₹500</button>', html=True)

    # ── Lists ──
    def test_guests_in_house_first_out_on_top_and_searchable(self):
        ravi = self.make_guest('Ravi', '9222222222')
        later, sooner = self.stay(self.beds[0], 4), self.stay(self.beds[1], 1, guest=ravi)
        url = reverse('reception:active_stays')
        self.assertEqual([s.pk for s in self.client.get(url).context['stays']], [sooner.pk, later.pk])
        self.assertEqual([s.pk for s in self.client.get(url, {'q': 'ravi'}).context['stays']], [sooner.pk])

    def test_bookings_next_arrival_first_and_searchable(self):
        gone, far, near = self.booking(0, status='cancelled'), self.booking(9), self.booking(1)
        url = reverse('bookings:dashboard')
        page = self.client.get(url)
        self.assertEqual([b.pk for b in page.context['bookings']], [near.pk, far.pk, gone.pk])
        self.assertContains(page, reverse('bookings:start_checkin', args=[near.pk]))
        self.assertEqual(len(self.client.get(url, {'q': '9876543210'}).context['bookings']), 3)
        self.assertEqual(len(self.client.get(url, {'q': 'nobody'}).context['bookings']), 0)

    def test_checked_in_booking_opens_the_stay(self):
        booking = self.booking(0, status='checked_in')
        stay = self.stay(self.beds[0], 2, booking=booking)
        self.assertContains(self.client.get(reverse('bookings:dashboard')), reverse('reception:stay_detail', args=[stay.pk]))
