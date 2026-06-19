from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image
from io import BytesIO

from audit.models import AuditLog
from properties.models import Property

from .models import InventoryItem, InventoryTransaction
from .views import _apply_stock_update_rows, _create_import_rows, _validate_import_rows, _validate_stock_update_rows


def tiny_image():
    buffer = BytesIO()
    Image.new('RGB', (12, 12), 'white').save(buffer, format='PNG')
    buffer.seek(0)
    return SimpleUploadedFile('product.png', buffer.read(), content_type='image/png')


class InventoryPhase2Tests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='dormer-test')
        self.user = get_user_model().objects.create_user(username='stock', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.save()
        self.item = InventoryItem.objects.create(
            property=self.property,
            name='Beverage Bottle',
            category=InventoryItem.Category.BEVERAGES,
            current_stock=10,
            low_stock_threshold=5,
        )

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
