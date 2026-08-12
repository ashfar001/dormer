from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image
from io import BytesIO

from accounts.models import StaffProfile
from audit.models import AuditLog
from properties.models import Property

from .models import GuestPurchase, InventoryItem, InventoryTransaction, Supplier
from .views import _apply_stock_update_rows, _create_import_rows, _validate_import_rows, _validate_stock_update_rows


def tiny_image():
    buffer = BytesIO()
    Image.new('RGB', (12, 12), 'white').save(buffer, format='PNG')
    buffer.seek(0)
    return SimpleUploadedFile('product.png', buffer.read(), content_type='image/png')


class InventoryPhase2Tests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='dormer-test')
        self.property.set_stock_action_password('shelf-pin-9')
        self.property.save(update_fields=['stock_action_password'])
        self.user = get_user_model().objects.create_user(username='stock', password='pass12345')
        self.user.staff_profile.property = self.property
        # Inventory management is admin-only.
        self.user.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.user.staff_profile.save()
        self.item = InventoryItem.objects.create(
            property=self.property,
            name='Beverage Bottle',
            category=InventoryItem.Category.BEVERAGES,
            current_stock=10,
            low_stock_threshold=5,
        )

    def test_bill_numbers_generated_in_the_same_second_are_unique(self):
        numbers = {GuestPurchase.next_bill_number() for _ in range(50)}
        self.assertEqual(len(numbers), 50)

    def test_stock_in_and_stock_out_update_current_stock(self):
        InventoryTransaction.objects.create(
            property=self.property,
            item=self.item,
            movement_type=InventoryTransaction.MovementType.STOCK_IN,
            quantity=5,
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 15)

        InventoryTransaction.objects.create(
            property=self.property,
            item=self.item,
            movement_type=InventoryTransaction.MovementType.STOCK_OUT,
            quantity=4,
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 11)

    def test_stock_out_cannot_exceed_available_stock(self):
        with self.assertRaises(ValidationError):
            InventoryTransaction.objects.create(
                property=self.property,
                item=self.item,
                movement_type=InventoryTransaction.MovementType.STOCK_OUT,
                quantity=99,
            )

    def test_inventory_dashboard_renders_and_logs_new_item(self):
        self.client.login(username='stock', password='pass12345')
        response = self.client.get(reverse('inventory:dashboard'))
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse('inventory:add_item'), {
            'image': tiny_image(),
            'name': 'Biscuits',
            'category': InventoryItem.Category.FOOD_SNACKS,
            'current_stock': '5',
            'unit': 'pcs',
            'purchase_price': '5',
            'selling_price': '10',
            'low_stock_threshold': '10',
            'stock_action_password': 'shelf-pin-9',
        }, format='multipart')
        self.assertRedirects(response, reverse('inventory:dashboard'))
        self.assertTrue(AuditLog.objects.filter(action='inventory.item_created').exists())

    def test_bulk_import_updates_existing_sku_without_duplicate(self):
        self.item.sku = 'WTR-001'
        self.item.barcode = '890000000001'
        self.item.selling_price = 15
        self.item.save()
        rows = [{
            'product_name': 'Water Bottle 1L',
            'category': InventoryItem.Category.BEVERAGES,
            'sku': 'WTR-001',
            'barcode': '',
            'current_stock': '30',
            'minimum_stock': '12',
            'unit': 'pcs',
            'purchase_price': '9',
            'selling_price': '20',
            'supplier': 'Local Distributor',
            'expiry_date': '',
            'notes': 'Updated by bulk import',
        }]
        preview = _validate_import_rows(rows, self.property)
        self.assertEqual(preview['update_count'], 1)
        summary = _create_import_rows(preview['valid_rows'], self.property)
        self.assertEqual(summary['updated'], 1)
        self.assertEqual(InventoryItem.objects.filter(property=self.property, sku='WTR-001').count(), 1)
        self.item.refresh_from_db()
        self.assertEqual(self.item.name, 'Water Bottle 1L')
        self.assertEqual(self.item.barcode, '890000000001')
        self.assertEqual(self.item.current_stock, 30)

    def test_stock_update_import_creates_movement_history(self):
        self.item.sku = 'BEV-001'
        self.item.save()
        rows = [{
            'sku': 'BEV-001',
            'barcode': '',
            'product_name': '',
            'category': '',
            'quantity': '4',
            'movement_type': InventoryTransaction.MovementType.STOCK_IN,
            'reason': InventoryTransaction.Reason.PURCHASE,
            'notes': 'Bulk stock in',
        }]
        preview = _validate_stock_update_rows(rows, self.property)
        self.assertEqual(preview['stock_update_count'], 1)
        summary = _apply_stock_update_rows(preview['valid_rows'], self.property, self.user)
        self.assertEqual(summary['updated'], 1)
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 14)
        self.assertTrue(self.item.transactions.filter(notes='Bulk stock in').exists())

    def test_archive_product_sets_archived_at_and_hides_active_item(self):
        self.item.archive()
        self.item.refresh_from_db()
        self.assertFalse(self.item.is_active)
        self.assertTrue(self.item.is_archived)
        self.assertIsNotNone(self.item.archived_at)

    def test_delete_archives_product_with_history(self):
        self.client.login(username='stock', password='pass12345')
        InventoryTransaction.objects.create(
            property=self.property,
            item=self.item,
            movement_type=InventoryTransaction.MovementType.STOCK_IN,
            quantity=1,
        )
        response = self.client.post(reverse('inventory:delete_item', args=[self.item.pk]))
        self.assertRedirects(response, reverse('inventory:dashboard'))
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_archived)
        self.assertTrue(AuditLog.objects.filter(action='inventory.item_archived').exists())

    def test_superadmin_can_delete_unused_product(self):
        admin = get_user_model().objects.create_superuser(username='admin', password='pass12345')
        unused = InventoryItem.objects.create(
            property=self.property,
            name='Unused Tissue',
            category=InventoryItem.Category.PERSONAL_CARE,
            current_stock=0,
            low_stock_threshold=5,
        )
        self.client.force_login(admin)
        response = self.client.post(reverse('inventory:delete_item', args=[unused.pk]))
        self.assertRedirects(response, reverse('inventory:dashboard'))
        self.assertFalse(InventoryItem.objects.filter(pk=unused.pk).exists())


class SupplierManagementTests(TestCase):
    """Suppliers used to be Django-Admin-only — SupplierForm existed but no
    view ever used it. Covers the new list/add/edit flow that replaces it."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='supplier-test')
        self.admin = get_user_model().objects.create_user(username='supadmin', password='pass12345')
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.save()
        self.receptionist = get_user_model().objects.create_user(username='suprecep', password='pass12345')
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.save()
        self.supplier = Supplier.objects.create(property=self.property, name='Local Snacks Co', phone='9998887770')

    def test_supplier_list_renders_for_admin(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('inventory:supplier_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Local Snacks Co')

    def test_receptionist_cannot_manage_suppliers(self):
        # Inventory management (including suppliers) is admin-only, same as
        # every other inventory management view.
        self.client.force_login(self.receptionist)
        self.assertEqual(self.client.get(reverse('inventory:supplier_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('inventory:add_supplier')).status_code, 403)

    def test_admin_can_add_supplier(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('inventory:add_supplier'), {
            'name': 'Fresh Foods Traders', 'phone': '9001122334', 'email': 'orders@freshfoods.test',
            'address': '', 'notes': '',
        })
        self.assertRedirects(response, reverse('inventory:supplier_list'))
        supplier = Supplier.objects.get(name='Fresh Foods Traders')
        self.assertEqual(supplier.property, self.property)

    def test_admin_can_edit_supplier(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('inventory:edit_supplier', args=[self.supplier.pk]), {
            'name': 'Local Snacks Co', 'phone': '9998887771', 'email': '', 'address': '', 'notes': 'Updated contact',
        })
        self.assertRedirects(response, reverse('inventory:supplier_list'))
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.phone, '9998887771')
        self.assertEqual(self.supplier.notes, 'Updated contact')

    def test_duplicate_supplier_name_is_a_form_error_not_a_500(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('inventory:add_supplier'), {
            'name': self.supplier.name, 'phone': '', 'email': '', 'address': '', 'notes': '',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'name', [f'A supplier named “{self.supplier.name}” already exists for this property.'])
        self.assertEqual(Supplier.objects.filter(property=self.property, name=self.supplier.name).count(), 1)

    def test_editing_a_supplier_can_keep_its_own_name(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('inventory:edit_supplier', args=[self.supplier.pk]), {
            'name': self.supplier.name, 'phone': '1112223334', 'email': '', 'address': '', 'notes': '',
        })
        self.assertRedirects(response, reverse('inventory:supplier_list'))
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.phone, '1112223334')

    def test_new_supplier_is_available_when_recording_a_purchase(self):
        # The core "don't break existing flows" check: a supplier added
        # through the new UI must show up in InventoryTransactionForm's
        # supplier choices exactly like one added via Django Admin would.
        self.client.force_login(self.admin)
        self.client.post(reverse('inventory:add_supplier'), {
            'name': 'Wholesale Depot', 'phone': '', 'email': '', 'address': '', 'notes': '',
        })
        response = self.client.get(reverse('inventory:add_transaction'))
        self.assertContains(response, 'Wholesale Depot')


class StockActionPasswordTests(TestCase):
    """Shared, Settings-configured password gating Add Product and Stock
    In/Out. Replaces the earlier Manager-only/personal-password design:
    any role that can already reach these admin-only forms may use them,
    provided they know the property's stock action password. POS/guest
    purchases are untouched."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='stock-pw-test')
        self.property.set_stock_action_password('warehouse-42')
        self.property.save(update_fields=['stock_action_password'])
        self.admin = get_user_model().objects.create_user(username='pwadmin', password='pass12345')
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.save()
        self.receptionist = get_user_model().objects.create_user(username='pwrecep', password='pass12345')
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.save()
        self.item = InventoryItem.objects.create(
            property=self.property, name='Bottled Water', category=InventoryItem.Category.BEVERAGES,
            current_stock=50, low_stock_threshold=10,
        )

    # ---- Add Product ----------------------------------------------------

    def _add_product(self, **overrides):
        self.client.force_login(self.admin)
        data = {
            'image': tiny_image(), 'name': 'New Snack', 'category': InventoryItem.Category.FOOD_SNACKS,
            'current_stock': '20', 'unit': 'pcs', 'purchase_price': '5', 'selling_price': '10',
            'low_stock_threshold': '5', 'stock_action_password': 'warehouse-42',
        }
        data.update(overrides)
        return self.client.post(reverse('inventory:add_item'), data, format='multipart')

    def test_add_product_without_password_is_rejected(self):
        response = self._add_product(stock_action_password='')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(InventoryItem.objects.filter(name='New Snack').exists())

    def test_add_product_with_wrong_password_is_rejected(self):
        response = self._add_product(stock_action_password='not-it')
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'stock_action_password', 'Incorrect stock action password.')
        self.assertFalse(InventoryItem.objects.filter(name='New Snack').exists())

    def test_add_product_with_correct_password_succeeds(self):
        response = self._add_product()
        self.assertRedirects(response, reverse('inventory:dashboard'))
        self.assertTrue(InventoryItem.objects.filter(name='New Snack', property=self.property).exists())

    def test_add_product_blocked_when_no_password_configured(self):
        self.property.stock_action_password = ''
        self.property.save(update_fields=['stock_action_password'])
        response = self._add_product()
        self.assertEqual(response.status_code, 200)
        self.assertFormError(
            response.context['form'], 'stock_action_password',
            'No stock action password has been set yet. Ask a Property Admin to set one under Settings › System.',
        )
        self.assertFalse(InventoryItem.objects.filter(name='New Snack').exists())

    def test_editing_a_product_does_not_ask_for_the_password(self):
        # Only creation is gated — matches what was actually requested.
        self.client.force_login(self.admin)
        response = self.client.get(reverse('inventory:edit_item', args=[self.item.pk]))
        self.assertNotContains(response, 'stock_action_password')

    def test_receptionist_cannot_reach_add_product_at_all(self):
        # The shared password is a second layer on top of the existing
        # admin-only page gate (INVENTORY_ROLES), not a replacement for it.
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse('inventory:add_item'))
        self.assertEqual(response.status_code, 403)

    # ---- Stock In / Stock Out / Adjustment ------------------------------

    def _movement(self, **overrides):
        self.client.force_login(self.admin)
        data = {
            'item': self.item.pk, 'movement_type': InventoryTransaction.MovementType.STOCK_IN,
            'quantity': '5', 'stock_action_password': 'warehouse-42',
            'movement_date': '2026-01-01T10:00',
        }
        data.update(overrides)
        return self.client.post(reverse('inventory:add_transaction'), data)

    def test_stock_in_without_password_is_rejected_and_stock_unchanged(self):
        response = self._movement(stock_action_password='')
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 50)

    def test_stock_in_with_wrong_password_is_rejected(self):
        response = self._movement(stock_action_password='nope')
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'stock_action_password', 'Incorrect stock action password.')
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 50)

    def test_stock_in_with_correct_password_succeeds(self):
        response = self._movement()
        self.assertRedirects(response, reverse('inventory:dashboard'))
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 55)

    def test_stock_out_requires_the_password_too(self):
        response = self._movement(movement_type=InventoryTransaction.MovementType.STOCK_OUT, quantity='3')
        self.assertRedirects(response, reverse('inventory:dashboard'))
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 47)

    def test_adjustment_is_available_again_behind_the_password(self):
        # Adjustment (a correction, not a delta) used to live behind a
        # separate Manager-only page; it's now just another guarded
        # movement type on the same Stock In/Out form.
        response = self._movement(movement_type=InventoryTransaction.MovementType.ADJUSTMENT, quantity='33')
        self.assertRedirects(response, reverse('inventory:dashboard'))
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 33)

    def test_adjustment_to_zero_is_rejected_with_a_clear_message(self):
        response = self._movement(movement_type=InventoryTransaction.MovementType.ADJUSTMENT, quantity='0')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'greater than zero')

    def test_stock_movement_writes_an_audit_log_entry(self):
        self._movement()
        entry = AuditLog.objects.get(action='inventory.stock_moved')
        self.assertEqual(entry.actor, self.admin)
        self.assertEqual(entry.property, self.property)
        self.assertEqual(entry.metadata['authorized_via'], 'stock_action_password')

    def test_receptionist_cannot_reach_stock_movement_form_at_all(self):
        # Still admin-only at the page level (INVENTORY_ROLES) — the shared
        # password is a second layer, not a replacement for that gate.
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse('inventory:add_transaction'))
        self.assertEqual(response.status_code, 403)

    # ---- POS is untouched -------------------------------------------------

    def test_pos_guest_purchase_page_never_asks_for_the_stock_password(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse('inventory:guest_purchase'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'stock_action_password')

    # ---- Settings: who can set/change the password -----------------------

    def test_property_admin_can_change_the_stock_password_with_the_current_one(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('core:settings_system'), {
            'current_password': 'warehouse-42', 'new_password': 'new-shared-pin', 'confirm_password': 'new-shared-pin',
        })
        self.assertRedirects(response, reverse('core:settings_system'))
        self.property.refresh_from_db()
        self.assertTrue(self.property.check_stock_action_password('new-shared-pin'))
        self.assertFalse(self.property.check_stock_action_password('warehouse-42'))

    def test_changing_the_stock_password_without_the_current_one_is_rejected(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('core:settings_system'), {
            'new_password': 'new-shared-pin', 'confirm_password': 'new-shared-pin',
        })
        self.assertEqual(response.status_code, 200)
        self.property.refresh_from_db()
        self.assertTrue(self.property.check_stock_action_password('warehouse-42'))  # unchanged

    def test_changing_the_stock_password_with_the_wrong_current_one_is_rejected(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('core:settings_system'), {
            'current_password': 'not-it', 'new_password': 'new-shared-pin', 'confirm_password': 'new-shared-pin',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'current_password', ['Current stock password is incorrect.'])
        self.property.refresh_from_db()
        self.assertTrue(self.property.check_stock_action_password('warehouse-42'))  # unchanged

    def test_stock_password_is_never_stored_in_plaintext(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('core:settings_system'), {
            'current_password': 'warehouse-42', 'new_password': 'plaintext-check-pin', 'confirm_password': 'plaintext-check-pin',
        })
        self.property.refresh_from_db()
        self.assertNotEqual(self.property.stock_action_password, 'plaintext-check-pin')

    def test_mismatched_confirmation_is_rejected(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('core:settings_system'), {
            'current_password': 'warehouse-42', 'new_password': 'one-shared-pin', 'confirm_password': 'a-different-pin',
        })
        self.assertEqual(response.status_code, 200)
        self.property.refresh_from_db()
        self.assertTrue(self.property.check_stock_action_password('warehouse-42'))  # unchanged

    def test_receptionist_cannot_change_the_stock_password(self):
        self.client.force_login(self.receptionist)
        response = self.client.get(reverse('core:settings_system'))
        self.assertEqual(response.status_code, 403)


class POSSaleTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='pos-test')
        self.user = get_user_model().objects.create_user(username='pos', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.user.staff_profile.save()
        self.item = InventoryItem.objects.create(
            property=self.property,
            name='Water Bottle',
            category=InventoryItem.Category.BEVERAGES,
            current_stock=5,
            low_stock_threshold=1,
            selling_price=20,
        )
        self.client.login(username='pos', password='pass12345')

    def _sell(self, quantity):
        import json
        return self.client.post(
            reverse('inventory:pos_api_sale'),
            data=json.dumps({'cart': [{'product_id': self.item.pk, 'quantity': quantity}], 'payment_method': 'cash'}),
            content_type='application/json',
        )

    def test_selling_more_than_stock_is_rejected(self):
        response = self._sell(10)
        self.assertEqual(response.status_code, 400)
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 5)

    def test_selling_exact_stock_succeeds_and_depletes(self):
        response = self._sell(5)
        self.assertEqual(response.status_code, 200)
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 0)

    def test_second_sale_after_depletion_is_rejected(self):
        self._sell(5)
        response = self._sell(1)
        self.assertEqual(response.status_code, 400)
        self.item.refresh_from_db()
        self.assertEqual(self.item.current_stock, 0)
