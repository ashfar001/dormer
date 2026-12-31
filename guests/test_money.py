import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from finance.models import Payment
from bookings.models import Booking
from guests.billing import outstanding_balances
from guests.models import Guest, GuestDocument, GuestStay
from guests.services import checkout_stay, compute_stay_balance, extend_stay, refresh_payment_status
from inventory.models import GuestPurchase, GuestPurchaseItem, InventoryItem
from loyalty.services import guest_stats
from properties.models import Bed, Property, Room


class MoneyTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('boss', password='x')
        self.property = Property.objects.create(name='P', code='p1')
        room = Room.objects.create(property=self.property, name='R', dorm_gender='mixed')
        self.bed = Bed.objects.create(room=room, label='B1', status=Bed.Status.OCCUPIED)
        self.guest = Guest.objects.create(name='Asha', mobile_number='9000000001', gender='female')
        today = timezone.localdate()
        self.stay = GuestStay.objects.create(
            guest=self.guest, property=self.property, bed=self.bed, room_price=500,
            check_in_date=today - datetime.timedelta(days=2), checkout_date=today,
            status=GuestStay.Status.APPROVED, approved_at=timezone.now(), purpose_of_visit='x',
        )

    def pay(self, amount):
        return Payment.objects.create(property=self.property, guest=self.guest, stay=self.stay,
                                      amount=amount, method='cash', status='collected')

    def test_paying_half_at_checkout_is_partial(self):
        stay = checkout_stay(self.stay, self.user, {'amount_paid': Decimal('500'), 'payment_method': 'cash'})
        self.assertEqual(stay.payment_status, 'partial')

    def test_a_payment_counts_once_towards_loyalty(self):
        self.pay(500)
        self.assertEqual(guest_stats(self.guest)[1], Decimal('500'))

    # ── What a guest owes ──
    def test_paying_in_full_at_checkout_is_paid(self):
        stay = checkout_stay(self.stay, self.user, {'amount_paid': Decimal('1000'), 'payment_method': 'cash'})
        self.assertEqual(stay.payment_status, 'paid')

    def test_desk_payment_updates_the_label_and_void_takes_it_back(self):
        self.client.force_login(self.user)
        self.client.post(reverse('reception:take_payment', args=[self.stay.pk]), {'amount': '1000', 'method': 'upi'})
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.payment_status, 'paid')
        payment = self.stay.payments.get()
        self.client.post(reverse('finance:payment_void', args=[payment.pk]), {'reason': 'typo'})
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.payment_status, 'unpaid')

    def test_finance_payment_goes_to_the_current_stay(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse('finance:add_payment'), {'stay': self.stay.pk})
        self.assertContains(page, 'value="1000.00"')
        self.client.post(reverse('finance:add_payment'), {'guest': self.guest.pk, 'amount': '400', 'method': 'cash'})
        self.stay.refresh_from_db()
        self.assertEqual((self.stay.payments.count(), self.stay.payment_status), (1, 'partial'))

    def test_more_nights_reopen_a_paid_stay(self):
        self.pay(1000)
        refresh_payment_status(self.stay)
        self.assertEqual(self.stay.payment_status, 'paid')
        stay = extend_stay(self.stay, self.stay.checkout_date + datetime.timedelta(days=1), self.user)
        self.assertEqual(stay.payment_status, 'partial')

    def test_checkout_box_charges_the_nights_stayed(self):
        GuestStay.objects.filter(pk=self.stay.pk).update(checkout_date=timezone.localdate() + datetime.timedelta(days=3))
        self.client.force_login(self.user)
        page = self.client.get(reverse('reception:stay_detail', args=[self.stay.pk]))
        self.assertEqual(page.context['balance_due'], Decimal('2500'))
        self.assertEqual(page.context['checkout_due'], Decimal('1000'))
        self.assertContains(page, 'charged for 2 nights')

    def test_finance_total_is_the_sum_of_the_bills(self):
        Payment.objects.create(property=self.property, guest=self.guest, amount=150, method='cash')
        self.pay(100)
        bill = GuestPurchase.objects.create(
            property=self.property, guest=self.guest, stay=self.stay, bill_number='B1', payment_status='pending', total=0)
        item = InventoryItem.objects.create(property=self.property, name='Water', current_stock=5, selling_price=40)
        GuestPurchaseItem.objects.create(purchase=bill, product=item, quantity=1, unit_price=40)
        bill.recalculate()
        balance = compute_stay_balance(self.stay)[2]
        self.assertEqual(balance, Decimal('790'))
        self.assertEqual(outstanding_balances(GuestStay.objects.filter(pk=self.stay.pk))[self.stay.pk], balance)

    def test_turned_away_guests_are_not_arrivals_or_debts(self):
        GuestStay.objects.filter(pk=self.stay.pk).update(status='rejected', check_in_date=timezone.localdate())
        self.client.force_login(self.user)
        page = self.client.get(reverse('core:home'))
        self.assertEqual((page.context['today_checkins_count'], page.context['pending_payment_count']), (0, 0))

    def test_export_follows_the_filters(self):
        self.pay(500)
        self.client.force_login(self.user)
        export = reverse('finance:payment_export')
        self.assertIn('500', self.client.get(export, {'method': 'cash'}).content.decode())
        self.assertNotIn('500', self.client.get(export, {'method': 'card'}).content.decode())

    def test_saving_a_form_goes_back_to_where_it_was_opened(self):
        self.client.force_login(self.user)
        form, here = reverse('finance:add_expense'), reverse('finance:expense_list')
        page = self.client.get(form, HTTP_REFERER=f'http://testserver{here}?category=x')
        self.assertContains(page, f'name="next" value="{here}?category=x"')
        for back, lands in ((here, here), ('https://evil.example/', reverse('finance:dashboard')),
                            ('//evil.example/', reverse('finance:dashboard'))):
            data = {'category': 'other', 'amount': '10', 'expense_date': '2026-01-01', 'payment_method': 'cash',
                    'method': 'cash', 'title': 'Soap', 'description': 'Soap', 'paid_to': 'Shop', 'next': back}
            response = self.client.post(form, data)
            self.assertEqual(response.status_code, 302, getattr(response, 'context', None) and response.context['form'].errors)
            self.assertEqual(response.url, lands)

    # ── Typing something odd shows a message, not a crash ──
    def test_blank_and_odd_input_never_crashes(self):
        self.client.force_login(self.user)
        for name in ('finance:add_payment', 'finance:add_expense', 'bookings:add_booking', 'inventory:add_transaction'):
            self.assertEqual(self.client.post(reverse(name), {}).status_code, 200, name)
        for name in ('finance:payment_list', 'finance:payment_export', 'finance:expense_list', 'finance:expense_export',
                     'finance:closing_list', 'reports:revenue', 'reports:inventory', 'reports:guests',
                     'reports:operations', 'attendance:records', 'core:audit_logs', 'reception:police_verification',
                     'reception:guest_register', 'inventory:dashboard'):
            odd = {key: '2026-99-99' for key in ('from', 'to', 'date', 'date_from', 'date_to', 'supplier')}
            self.assertEqual(self.client.get(reverse(name), odd).status_code, 200, name)
        switch = reverse('core:switch_property')
        self.assertRedirects(self.client.post(switch, {'property_id': 'abc', 'next': '7'}), reverse('core:home'))


class StaffAccessTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='P', code='p1')
        self.admin = self.person('padmin', 'property_admin')
        self.guest = Guest.objects.create(name='Asha', mobile_number='9000000001', gender='female')

    def person(self, name, role):
        user = get_user_model().objects.create_user(name, password='x')
        user.staff_profile.role, user.staff_profile.property = role, self.property
        user.staff_profile.save()
        return user

    def test_only_the_front_desk_and_admins_open_guest_ids(self):
        document = GuestDocument.objects.create(
            guest=self.guest, property=self.property, original_filename='id.png',
            file=SimpleUploadedFile('id.png', b'x'))
        self.addCleanup(document.file.delete, save=False)
        url = reverse('secure:document', args=[document.pk])
        for role, code in (('receptionist', 200), ('super_admin', 200), ('staff', 404), ('accountant', 404), ('manager', 404)):
            self.client.force_login(self.person(role, role))
            response = self.client.get(url)
            self.assertEqual(response.status_code, code, role)
            if response.streaming:
                self.assertEqual(b''.join(response.streaming_content), b'x')  # also closes the file

    def test_property_admin_cannot_make_or_change_a_super_admin(self):
        boss, clerk = self.person('boss', 'super_admin'), self.person('clerk', 'receptionist')
        self.client.force_login(self.admin)
        self.client.post(reverse('accounts:edit_staff', args=[clerk.staff_profile.pk]),
                         {'role': 'super_admin', 'property': self.property.pk})
        clerk.staff_profile.refresh_from_db()
        self.assertEqual(clerk.staff_profile.role, 'receptionist')
        self.assertEqual(self.client.post(reverse('accounts:deactivate_staff', args=[boss.staff_profile.pk])).status_code, 404)

    def test_deactivated_staff_can_be_let_back_in(self):
        clerk = self.person('clerk', 'receptionist')
        self.client.force_login(self.admin)
        for name, active in (('accounts:deactivate_staff', False), ('accounts:reactivate_staff', True)):
            self.client.post(reverse(name, args=[clerk.staff_profile.pk]))
            clerk.refresh_from_db()
            self.assertEqual(clerk.is_active, active)
        self.assertContains(self.client.get(reverse('core:staff')), 'clerk')

    def test_bed_marked_ready_from_housekeeping_returns_there(self):
        bed = Bed.objects.create(room=Room.objects.create(property=self.property, name='R'), label='1', status='cleaning')
        self.client.force_login(self.admin)
        page = reverse('core:housekeeping')
        self.assertContains(self.client.get(page), 'Ready')
        self.assertRedirects(
            self.client.post(reverse('properties:set_bed_status', args=[bed.pk]), {'status': 'available', 'next': page}), page)
        bed.refresh_from_db()
        self.assertEqual(bed.status, 'available')

    def test_every_page_counts_the_same_beds(self):
        room = Room.objects.create(property=self.property, name='R')
        guest_in, booked, free = (Bed.objects.create(room=room, label=label, status='available') for label in 'ABC')
        today = timezone.localdate()
        tomorrow = today + datetime.timedelta(days=1)
        # Leaves today, not checked out, and the bed was marked available by hand.
        GuestStay.objects.create(guest=self.guest, property=self.property, bed=guest_in, status='approved',
                                 check_in_date=today - datetime.timedelta(days=1), checkout_date=today, room_price=1)
        Booking.objects.create(property=self.property, guest=self.guest, check_in_date=today, checkout_date=tomorrow,
                               status='reserved').beds.add(booked)
        Bed.objects.filter(pk=guest_in.pk).update(status='available')
        self.client.force_login(self.admin)
        home = self.client.get(reverse('core:home')).context
        desk = self.client.get(reverse('reception:dashboard')).context
        rooms = self.client.get(reverse('core:housekeeping')).context
        report = self.client.get(reverse('reports:dashboard')).context
        self.assertEqual((home['occupied_beds_count'], home['available_beds_count']), (1, 1))
        self.assertEqual((desk['occupied_beds_count'], desk['available_beds_count']), (1, 1))
        self.assertEqual((rooms['occupied_count'], rooms['ready_count']), (1, 1))
        self.assertEqual(report['active_stays'], 1)
        building = self.client.get(reverse('properties:building_data')).json()
        self.assertEqual(building['nights'][0]['filled'], 1)
