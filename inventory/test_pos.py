import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from finance.models import Payment
from guests.models import Guest, GuestStay
from inventory.barcodes import code128_svg, code128_widths
from inventory.models import GuestPurchase, InventoryItem
from inventory.views import _product_image_url
from properties.models import Bed, Property, Room


class Code128Tests(SimpleTestCase):
    def test_known_code(self):
        # "A" in Code 128 B: start 104, A = 33, check (104 + 33) % 103 = 34, stop.
        self.assertEqual(code128_widths('A'), '211214' + '111323' + '131123' + '2331112')

    def test_every_symbol_is_as_wide_as_it_must_be(self):
        text = ''.join(chr(c) for c in range(32, 72))
        self.assertEqual(sum(map(int, code128_widths(text))), 11 * (len(text) + 2) + 13)

    def test_text_that_cannot_be_a_barcode(self):
        for bad in ('', 'é', '₹20', 'x' * 41):
            self.assertEqual(code128_svg(bad), '')

    def test_label_text_is_escaped(self):
        self.assertNotIn('"><script>', code128_svg('"><script>'))


class PosTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='P', code='p')
        room = Room.objects.create(property=self.property, name='R1', dorm_gender='mixed')
        self.bed = Bed.objects.create(room=room, label='B1')
        self.water = self.product('Water', '8901234567894', 20, 10)
        self.soda = self.product('Soda', '012345678905', 40, 10)
        self.guest = Guest.objects.create(name='Asha', mobile_number='9876543210', gender='female')
        today = timezone.localdate()
        GuestStay.objects.create(
            guest=self.guest, property=self.property, bed=self.bed, room_price=500, check_in_date=today,
            checkout_date=today + timezone.timedelta(days=2), status=GuestStay.Status.APPROVED,
            approved_at=timezone.now(), purpose_of_visit='x')
        self.desk = self.staff('desk', StaffProfile.Role.RECEPTIONIST)
        self.client.force_login(self.desk)

    def staff(self, name, role):
        user = get_user_model().objects.create_user(name, password='x')
        user.staff_profile.role, user.staff_profile.property = role, self.property
        user.staff_profile.save()
        return user

    def product(self, name, barcode, price, stock, **extra):
        return InventoryItem.objects.create(property=self.property, name=name, barcode=barcode, sku=f'SKU-{name}',
                                            category='beverages', selling_price=price, current_stock=stock, **extra)

    def sell(self, qty=1, **extra):
        return self.client.post(reverse('inventory:pos_api_sale'), json.dumps({
            'cart': [{'product_id': self.water.pk, 'quantity': qty}], 'payment_method': 'cash', **extra,
        }), content_type='application/json')

    def test_page_offers_every_product_and_only_used_categories(self):
        page = self.client.get(reverse('inventory:guest_purchase'))
        self.assertContains(page, 'class="till-item"', count=2)
        self.assertEqual([value for value, _label in page.context['categories']], ['beverages'])
        self.assertNotContains(page, 'data-add-url')  # adding products is for admins

    def test_pictures_match_whole_words(self):
        for name, picture in (('Padlock', 'generic'), ('Sanitary Pads', 'pads'), ('Toilet Roll', 'generic'), ('Masala Chips', 'chips')):
            self.assertIn(f'products/{picture}.', _product_image_url(InventoryItem(name=name)))

    def test_best_sellers_come_first(self):
        self.assertEqual(self.client.get(reverse('inventory:guest_purchase')).context['products'][0], self.soda)
        self.sell()
        self.assertEqual(self.client.get(reverse('inventory:guest_purchase')).context['products'][0], self.water)

    def test_sale_with_the_total_on_screen(self):
        response = self.sell(2, expected_total='40.00')
        self.assertTrue(response.json()['success'])
        self.assertEqual(Payment.objects.get().amount, Decimal('40'))

    def test_nothing_is_sold_when_the_price_changed_meanwhile(self):
        InventoryItem.objects.filter(pk=self.water.pk).update(selling_price=25)
        response = self.sell(2, expected_total='40.00')
        self.assertEqual(response.status_code, 400)
        self.assertIn('₹50', response.json()['error'])
        self.water.refresh_from_db()
        self.assertEqual(self.water.current_stock, 10)
        self.assertFalse(GuestPurchase.objects.exists() or Payment.objects.exists())

    def test_settling_a_bill_that_grew_meanwhile_is_refused(self):
        self.sell(1, guest_id=self.guest.pk, payment_method='room_bill')
        settle = reverse('inventory:pos_settle_open_bill', args=[self.guest.pk])
        send = lambda total: self.client.post(settle, json.dumps({'payment_method': 'upi', 'expected_total': total}),
                                              content_type='application/json')
        self.assertEqual(send('10.00').status_code, 400)
        self.assertTrue(GuestPurchase.objects.get().is_open)
        self.assertTrue(send('20.00').json()['success'])

    def test_barcode_found_as_upc_or_ean(self):
        for code, name in (('8901234567894', 'Water'), ('012345678905', 'Soda'), ('0012345678905', 'Soda')):
            data = self.client.get(reverse('inventory:pos_barcode_add'), {'barcode': code}).json()
            self.assertEqual(data['product']['name'], name)
        self.assertFalse(self.client.get(reverse('inventory:pos_barcode_add'), {'barcode': '999'}).json()['found'])

    def test_checked_in_guests_are_listed_before_typing(self):
        Guest.objects.create(name='Gone', mobile_number='1', gender='male')
        guests = self.client.get(reverse('inventory:pos_guest_search')).json()['guests']
        self.assertEqual([guest['name'] for guest in guests], ['Asha'])

    def test_labels_have_real_bars_and_safe_names(self):
        self.assertEqual(self.client.get(reverse('inventory:barcode_labels')).status_code, 403)
        self.client.force_login(self.staff('owner', StaffProfile.Role.PROPERTY_ADMIN))
        self.product('<b>Gum</b>', '', 5, 5)
        page = self.client.get(reverse('inventory:barcode_labels'), {'copies': '3'})
        self.assertContains(page, '<svg class="barcode"', count=6)
        self.assertContains(page, '1 left out')
        one = self.client.get(reverse('inventory:barcode_label', args=[self.water.pk]), {'copies': 'x'})
        self.assertContains(one, '<svg class="barcode"', count=1)
        self.assertNotContains(self.client.get(reverse('inventory:barcode_label', args=[InventoryItem.objects.get(barcode='').pk])), '<b>Gum')

    def test_unknown_barcode_leads_to_a_safe_add_link(self):
        self.client.force_login(self.staff('owner', StaffProfile.Role.PROPERTY_ADMIN))
        data = self.client.get(reverse('inventory:barcode_lookup'), {'barcode': 'a&b=1'}).json()
        self.assertTrue(data['add_url'].endswith('?barcode=a%26b%3D1'))
