from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from finance.models import Payment
from guests.models import Guest, GuestStay
from inventory.models import GuestPurchase, GuestPurchaseItem, InventoryItem, InventoryTransaction
from properties.models import Property


class ReportsTabsTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='reports-test')
        self.user = get_user_model().objects.create_user(username='analyst', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.ACCOUNTANT
        self.user.staff_profile.save()
        self.guest = Guest.objects.create(
            name='Report Guest', mobile_number='6666000011', address='Test',
            nationality='Indian', id_type='Passport', id_number='R123',
        )
        Payment.objects.create(property=self.property, guest=self.guest, amount=750, method=Payment.Method.UPI)
        InventoryItem.objects.create(
            property=self.property, name='Chips', category=InventoryItem.Category.FOOD_SNACKS,
            current_stock=2, low_stock_threshold=5,
        )
        GuestStay.objects.create(
            guest=self.guest, property=self.property,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=1),
            guest_count=1, purpose_of_visit='Tourism', status=GuestStay.Status.APPROVED,
        )
        self.client.login(username='analyst', password='pass12345')

    def test_all_five_tabs_render(self):
        for url_name in ('reports:dashboard', 'reports:revenue', 'reports:inventory', 'reports:guests', 'reports:operations'):
            response = self.client.get(reverse(url_name))
            self.assertEqual(response.status_code, 200, url_name)

    def test_revenue_export_csv_contains_upi_total(self):
        response = self.client.get(reverse('reports:revenue_export'))
        self.assertEqual(response['Content-Type'], 'text/csv')
        self.assertIn(b'750', response.content)

    def test_revenue_export_pdf_renders(self):
        response = self.client.get(reverse('reports:revenue_export_pdf'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_guests_export_csv_contains_guest_name(self):
        response = self.client.get(reverse('reports:guests_export'))
        self.assertIn(b'Report Guest', response.content)

    def test_inventory_report_shows_low_stock_item(self):
        response = self.client.get(reverse('reports:inventory'))
        self.assertContains(response, 'Chips')

    def test_operations_export_csv_renders(self):
        response = self.client.get(reverse('reports:operations_export'))
        self.assertEqual(response['Content-Type'], 'text/csv')


class InventoryPeriodReportTests(TestCase):
    """A CA reading this report needs opening/closing stock and sales for a
    chosen date range, not just today's snapshot — this covers that."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='inv-report-test')
        self.user = get_user_model().objects.create_user(username='ca_user', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.ACCOUNTANT
        self.user.staff_profile.save()
        self.guest = Guest.objects.create(
            name='Inventory Guest', mobile_number='6666000022', address='Test',
            nationality='Indian', id_type='Passport', id_number='I123',
        )
        self.item = InventoryItem.objects.create(
            property=self.property, name='Bottled Water', category=InventoryItem.Category.BEVERAGES,
            current_stock=0, low_stock_threshold=5, purchase_price=10, selling_price=20,
        )

        today = timezone.localdate()
        self.in_range_day = today - timedelta(days=5)
        self.before_range_day = today - timedelta(days=40)
        self.date_from = (today - timedelta(days=10)).isoformat()
        self.date_to = today.isoformat()

        # Stock received before the report window — should count toward
        # opening stock, not "stock in" for the range.
        old_in = InventoryTransaction.objects.create(
            property=self.property, item=self.item,
            movement_type=InventoryTransaction.MovementType.STOCK_IN, quantity=50, purchase_price=10,
        )
        InventoryTransaction.objects.filter(pk=old_in.pk).update(
            movement_date=timezone.make_aware(timezone.datetime.combine(self.before_range_day, timezone.datetime.min.time())),
        )

        # Stock received inside the window — should count as this period's
        # purchases.
        new_in = InventoryTransaction.objects.create(
            property=self.property, item=self.item,
            movement_type=InventoryTransaction.MovementType.STOCK_IN, quantity=20, purchase_price=10,
        )
        InventoryTransaction.objects.filter(pk=new_in.pk).update(
            movement_date=timezone.make_aware(timezone.datetime.combine(self.in_range_day, timezone.datetime.min.time())),
        )

        # A guest sale inside the window: creates both the sales-register
        # line and the matching stock-out movement, same as the POS flow.
        purchase = GuestPurchase.objects.create(
            guest=self.guest, property=self.property, bill_number=GuestPurchase.next_bill_number(),
        )
        GuestPurchaseItem.objects.create(purchase=purchase, product=self.item, quantity=6, unit_price=20, total_price=120)
        purchase.recalculate()
        sale_txn = InventoryTransaction.objects.create(
            property=self.property, item=self.item,
            movement_type=InventoryTransaction.MovementType.SALE, quantity=6,
            reason=InventoryTransaction.Reason.SOLD_TO_GUEST, guest=self.guest,
        )
        InventoryTransaction.objects.filter(pk=sale_txn.pk).update(
            movement_date=timezone.make_aware(timezone.datetime.combine(self.in_range_day, timezone.datetime.min.time())),
        )
        purchase.created_at = timezone.make_aware(timezone.datetime.combine(self.in_range_day, timezone.datetime.min.time()))
        purchase.save(update_fields=['created_at'])

        self.item.refresh_from_db()
        self.client.login(username='ca_user', password='pass12345')

    def test_report_separates_opening_stock_from_in_range_purchases(self):
        response = self.client.get(reverse('reports:inventory'), {'from': self.date_from, 'to': self.date_to})
        self.assertEqual(response.status_code, 200)
        category_summary = dict(response.context['category_summary'])
        row = category_summary[InventoryItem.Category.BEVERAGES]
        self.assertEqual(row['opening_qty'], 50)
        self.assertEqual(row['stock_in_qty'], 20)
        self.assertEqual(row['sold_qty'], 6)
        self.assertEqual(row['closing_qty'], 64)

    def test_report_excludes_purchase_before_range_from_stock_in(self):
        response = self.client.get(reverse('reports:inventory'), {'from': self.date_from, 'to': self.date_to})
        purchase_register = response.context['purchase_register']
        self.assertEqual(len(purchase_register), 1)
        self.assertEqual(purchase_register[0]['qty'], 20)

    def test_sales_register_reflects_guest_purchase_in_range(self):
        response = self.client.get(reverse('reports:inventory'), {'from': self.date_from, 'to': self.date_to})
        self.assertEqual(response.context['kpis']['sales_revenue'], 120)
        sales_by_product = dict(response.context['sales_by_product'])
        self.assertEqual(sales_by_product['Bottled Water']['qty'], 6)

    def test_item_detail_row_has_every_item_with_qty_in_stock(self):
        response = self.client.get(reverse('reports:inventory'), {'from': self.date_from, 'to': self.date_to})
        rows = {row['item'].name: row for row in response.context['item_detail_rows']}
        self.assertIn('Bottled Water', rows)
        row = rows['Bottled Water']
        self.assertEqual(row['category_label'], 'Beverages')
        self.assertEqual(row['opening_qty'], 50)
        self.assertEqual(row['closing_qty'], 64)
        self.assertEqual(row['current_stock'], self.item.current_stock)

    def test_item_detail_row_has_prices_and_totals(self):
        response = self.client.get(reverse('reports:inventory'), {'from': self.date_from, 'to': self.date_to})
        rows = {row['item'].name: row for row in response.context['item_detail_rows']}
        row = rows['Bottled Water']
        self.assertEqual(row['purchase_price'], 10)
        self.assertEqual(row['selling_price'], 20)
        self.assertEqual(row['purchase_total'], 200)  # 20 units in range * ₹10
        self.assertEqual(row['sales_total'], 120)  # 6 units sold * ₹20

    def test_inventory_export_pdf_renders(self):
        response = self.client.get(reverse('reports:inventory_export_pdf'), {'from': self.date_from, 'to': self.date_to})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_inventory_export_excel_has_stock_statement_and_summary(self):
        from openpyxl import load_workbook
        from io import BytesIO

        response = self.client.get(reverse('reports:inventory_export_excel'), {'from': self.date_from, 'to': self.date_to})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        self.assertTrue(response.content.startswith(b'PK'))  # xlsx is a zip archive

        wb = load_workbook(BytesIO(response.content))
        self.assertEqual(wb.sheetnames, ['Stock Statement', 'Summary', 'Daily Sales', 'Sales Register'])
        self.assertEqual(wb._active_sheet_index, 0)

        values = [[cell.value for cell in row] for row in wb['Stock Statement'].iter_rows()]
        header = next(row for row in values if row and row[0] == 'S.No')
        water = next(row for row in values if row and row[1] == 'Bottled Water')
        grand = next(row for row in values if row and row[1] == 'GRAND TOTAL')
        col = header.index
        self.assertEqual(water[col('Category')], 'Beverages')
        self.assertEqual(water[col('Opening Stock')], 50)
        self.assertEqual(water[col('Purchased')], 20)
        self.assertEqual(water[col('Sold')], 6)
        self.assertEqual(water[col('Closing Stock')], 64)
        self.assertEqual(water[col('Sold?')], 'Yes')
        self.assertAlmostEqual(water[col('% Sold')], 6 / 70)
        self.assertEqual(water[col('Purchase Amount (₹)')], 200)
        self.assertEqual(water[col('Sales Amount (₹)')], 120)
        self.assertEqual(water[col('Cost of Goods Sold (₹)')], 60)  # 6 sold * ₹10 cost
        self.assertEqual(water[col('Gross Profit (₹)')], 60)
        self.assertNotIn('Adjustment (+/−)', header)  # ledger reconciles, so no adjustment column
        self.assertEqual(grand[col('Sales Amount (₹)')], 120)

        summary = {row[0]: row[1] for row in wb['Summary'].iter_rows(values_only=True) if row[0]}
        self.assertEqual(summary['Sales'], 120)
        self.assertEqual(summary['      of which collected'], 120)
        self.assertEqual(summary['Less: Cost of goods sold'], 60)
        self.assertEqual(summary['Gross profit'], 60)
        self.assertAlmostEqual(summary['Gross profit margin (on sales)'], 0.5)

        daily = [row for row in wb['Daily Sales'].iter_rows(values_only=True) if row[0] == 'TOTAL']
        self.assertEqual(daily[0][4], 120)

    def test_inventory_export_excel_counts_pending_bills_and_splits_internal_use(self):
        from openpyxl import load_workbook
        from io import BytesIO

        in_range = timezone.make_aware(timezone.datetime.combine(self.in_range_day, timezone.datetime.min.time()))
        pending = GuestPurchase.objects.create(
            guest=self.guest, property=self.property, bill_number=GuestPurchase.next_bill_number(),
            payment_status=GuestPurchase.PaymentStatus.PENDING,
        )
        GuestPurchaseItem.objects.create(purchase=pending, product=self.item, quantity=2, unit_price=20, total_price=40)
        GuestPurchase.objects.filter(pk=pending.pk).update(created_at=in_range)
        for movement_type, qty in ((InventoryTransaction.MovementType.SALE, 2), (InventoryTransaction.MovementType.STOCK_OUT, 3)):
            txn = InventoryTransaction.objects.create(
                property=self.property, item=self.item, movement_type=movement_type, quantity=qty,
            )
            InventoryTransaction.objects.filter(pk=txn.pk).update(movement_date=in_range)

        response = self.client.get(reverse('reports:inventory_export_excel'), {'from': self.date_from, 'to': self.date_to})
        wb = load_workbook(BytesIO(response.content))
        values = [[cell.value for cell in row] for row in wb['Stock Statement'].iter_rows()]
        header = next(row for row in values if row and row[0] == 'S.No')
        water = next(row for row in values if row and row[1] == 'Bottled Water')
        col = header.index
        self.assertEqual(water[col('Sold')], 8)  # 6 paid + 2 pending
        self.assertEqual(water[col('Internal Use')], 3)
        self.assertEqual(water[col('Sales Amount (₹)')], 160)
        self.assertEqual(water[col('Cost of Goods Sold (₹)')], 80)  # internal use isn't charged against sales

        summary = {row[0]: row[1] for row in wb['Summary'].iter_rows(values_only=True) if row[0]}
        self.assertEqual(summary['Sales'], 160)
        self.assertEqual(summary['      of which pending (unpaid)'], 40)
        self.assertEqual(summary['Less: Internal use'], 3)

    def test_inventory_report_offers_today_and_this_week_presets(self):
        response = self.client.get(reverse('reports:inventory'))
        labels = [label for label, _, _ in response.context['presets']]
        for label in ('Today', 'This week', 'This month', 'Last month', 'Last 30 days', 'This year'):
            self.assertIn(label, labels)
        today = timezone.localdate().isoformat()
        self.assertIn(('Today', today, today), response.context['presets'])

    def test_a_property_scoped_receptionist_cannot_reach_inventory_report(self):
        recep = get_user_model().objects.create_user(username='inv_recep', password='pass12345')
        recep.staff_profile.property = self.property
        recep.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        recep.staff_profile.save()
        self.client.logout()
        self.client.login(username='inv_recep', password='pass12345')
        response = self.client.get(reverse('reports:inventory'))
        self.assertEqual(response.status_code, 403)
