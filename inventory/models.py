import uuid
from builtins import property as property_decorator
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone


class Supplier(models.Model):
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='suppliers')
    name = models.CharField(max_length=140)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['name']
        unique_together = [('property', 'name')]

    def __str__(self):
        return self.name


class InventoryItem(models.Model):
    class Category(models.TextChoices):
        FOOD_SNACKS = 'food_snacks', 'Food & Snacks'
        BEVERAGES = 'beverages', 'Beverages'
        PERSONAL_CARE = 'personal_care', 'Personal Care'
        WOMENS_ESSENTIALS = 'womens_essentials', "Women's Essentials"
        TRAVEL_ESSENTIALS = 'travel_essentials', 'Travel Essentials'
        CONSUMABLES = 'consumables', 'Consumables'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='inventory_items')
    name = models.CharField(max_length=140)
    category = models.CharField(max_length=32, choices=Category.choices, default=Category.CONSUMABLES)
    sku = models.CharField(max_length=80, blank=True)
    barcode = models.CharField(max_length=120, blank=True)
    image = models.ImageField(
        upload_to='inventory_products/',
        blank=True,
        validators=[FileExtensionValidator(['jpg', 'jpeg', 'png', 'webp'])],
    )
    supplier = models.ForeignKey(Supplier, on_delete=models.SET_NULL, null=True, blank=True, related_name='products')
    unit = models.CharField(max_length=24, default='pcs')
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    purchase_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    selling_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    current_stock = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    low_stock_threshold = models.DecimalField(max_digits=10, decimal_places=2, default=5)
    expiry_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        unique_together = [('property', 'name')]
        constraints = [
            models.UniqueConstraint(
                fields=['property', 'sku'],
                condition=~Q(sku=''),
                name='unique_inventory_sku_per_property',
            ),
            models.UniqueConstraint(
                fields=['property', 'barcode'],
                condition=~Q(barcode=''),
                name='unique_inventory_barcode_per_property',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.property})'

    @property_decorator
    def is_low_stock(self):
        return self.current_stock <= self.low_stock_threshold

    @property_decorator
    def stock_status(self):
        if self.current_stock <= 0:
            return 'out'
        if self.is_low_stock:
            return 'low'
        return 'healthy'

    def archive(self):
        self.is_active = False
        self.is_archived = True
        self.archived_at = timezone.now()
        self.save(update_fields=['is_active', 'is_archived', 'archived_at', 'updated_at'])

    def get_absolute_url(self):
        return reverse('inventory:item_detail', args=[self.pk])


class InventoryTransaction(models.Model):
    class MovementType(models.TextChoices):
        STOCK_IN = 'stock_in', 'Stock in'
        STOCK_OUT = 'stock_out', 'Stock out'
        SALE = 'sale', 'Sale'
        ADJUSTMENT = 'adjustment', 'Adjustment'
        DAMAGED = 'damaged', 'Damaged'
        EXPIRED = 'expired', 'Expired'
        RETURN = 'return', 'Return'

    class Reason(models.TextChoices):
        SOLD_TO_GUEST = 'sold_to_guest', 'Sold to guest'
        USED_INTERNALLY = 'used_internally', 'Used internally'
        DAMAGED = 'damaged', 'Damaged'
        EXPIRED = 'expired', 'Expired'
        ADJUSTMENT = 'adjustment', 'Adjustment'
        RETURNED = 'returned', 'Returned'
        PURCHASE = 'purchase', 'Purchase'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='inventory_transactions')
    item = models.ForeignKey(InventoryItem, on_delete=models.CASCADE, related_name='transactions')
    movement_type = models.CharField(max_length=24, choices=MovementType.choices)
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    previous_stock = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    new_stock = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    purchase_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    reason = models.CharField(max_length=32, choices=Reason.choices, blank=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.SET_NULL, null=True, blank=True, related_name='transactions')
    invoice_number = models.CharField(max_length=80, blank=True)
    guest = models.ForeignKey('guests.Guest', on_delete=models.SET_NULL, null=True, blank=True, related_name='inventory_movements')
    payment = models.ForeignKey('finance.Payment', on_delete=models.SET_NULL, null=True, blank=True, related_name='inventory_movements')
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    movement_date = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def clean(self):
        # A blank required box is reported by the field itself; these rules only
        # apply to what was filled in.
        item = self.item if self.item_id else None
        if item and self.property_id and item.property_id != self.property_id:
            raise ValidationError('Inventory item must belong to the same property.')
        if self.supplier and self.property_id and self.supplier.property_id != self.property_id:
            raise ValidationError('Supplier must belong to the same property.')
        if self.quantity is None:
            return
        if self.quantity <= 0:
            raise ValidationError('Quantity must be greater than zero.')
        if (
            item
            and self.movement_type in [
                self.MovementType.STOCK_OUT,
                self.MovementType.SALE,
                self.MovementType.DAMAGED,
                self.MovementType.EXPIRED,
            ]
            and item.current_stock < self.quantity
        ):
            raise ValidationError('Cannot stock out more than available quantity.')

    def apply_to_stock(self):
        self.previous_stock = self.item.current_stock
        if self.movement_type in [self.MovementType.STOCK_IN, self.MovementType.RETURN]:
            self.item.current_stock += self.quantity
        elif self.movement_type in [
            self.MovementType.STOCK_OUT,
            self.MovementType.SALE,
            self.MovementType.DAMAGED,
            self.MovementType.EXPIRED,
        ]:
            if self.item.current_stock < self.quantity:
                raise ValidationError('Cannot stock out more than available quantity.')
            self.item.current_stock -= self.quantity
        else:
            self.item.current_stock = self.quantity
        self.new_stock = self.item.current_stock
        self.item.save(update_fields=['current_stock', 'updated_at'])

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        self.full_clean()
        super().save(*args, **kwargs)
        if is_new:
            self.apply_to_stock()
            InventoryTransaction.objects.filter(pk=self.pk).update(
                previous_stock=self.previous_stock,
                new_stock=self.new_stock,
            )

    def __str__(self):
        return f'{self.item} - {self.get_movement_type_display()} {self.quantity}'


class GuestPurchase(models.Model):
    class PaymentMethod(models.TextChoices):
        CASH = 'cash', 'Cash'
        UPI = 'upi', 'UPI'
        CARD = 'card', 'Card'
        ROOM_BILL = 'room_bill', 'Open bill (pay later)'

    class PaymentStatus(models.TextChoices):
        COLLECTED = 'collected', 'Collected'
        PENDING = 'pending', 'Pending'

    guest = models.ForeignKey('guests.Guest', on_delete=models.SET_NULL, null=True, blank=True, related_name='inventory_purchases')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='guest_purchases')
    staff = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='inventory_sales')
    payment = models.ForeignKey('finance.Payment', on_delete=models.SET_NULL, null=True, blank=True, related_name='guest_purchases')
    bill_number = models.CharField(max_length=40, unique=True)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    payment_method = models.CharField(max_length=20, choices=PaymentMethod.choices, default=PaymentMethod.CASH)
    payment_status = models.CharField(max_length=16, choices=PaymentStatus.choices, default=PaymentStatus.COLLECTED)
    # A PENDING purchase is the guest's open bill (tab): later purchases are
    # appended to it until it's settled at the POS or swept up by checkout.
    stay = models.ForeignKey('guests.GuestStay', on_delete=models.SET_NULL, null=True, blank=True, related_name='pos_bills')
    settled_at = models.DateTimeField(null=True, blank=True)
    settled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='settled_pos_bills')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return self.bill_number

    @classmethod
    def next_bill_number(cls):
        # Two sales in the same second would collide on a timestamp alone
        # (bill_number is unique) — a short random suffix avoids that
        # without needing a database sequence.
        return f'DMR-SALE-{timezone.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:4].upper()}'

    @property_decorator
    def is_open(self):
        return self.payment_status == self.PaymentStatus.PENDING

    def recalculate(self):
        subtotal = sum((item.total_price for item in self.items.all()), Decimal('0'))
        self.subtotal = subtotal
        self.total = max(subtotal - self.discount, Decimal('0'))
        self.save(update_fields=['subtotal', 'total', 'updated_at'])

    def item_rounds(self):
        """Group line items by the minute they were added — one group per
        purchase round on an open bill."""
        rounds = []
        for item in self.items.all():
            key = timezone.localtime(item.added_at).replace(second=0, microsecond=0)
            if rounds and rounds[-1]['time'] == key:
                rounds[-1]['items'].append(item)
                rounds[-1]['total'] += item.total_price
            else:
                rounds.append({'time': key, 'items': [item], 'total': item.total_price})
        return rounds


class GuestPurchaseItem(models.Model):
    purchase = models.ForeignKey(GuestPurchase, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(InventoryItem, on_delete=models.PROTECT, related_name='sale_items')
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    total_price = models.DecimalField(max_digits=10, decimal_places=2)
    added_at = models.DateTimeField(default=timezone.now)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['added_at', 'id']

    def clean(self):
        if self.quantity <= 0:
            raise ValidationError('Quantity must be greater than zero.')
        if self.product.current_stock < self.quantity:
            raise ValidationError('Cannot sell more than available stock.')

    def save(self, *args, **kwargs):
        self.total_price = self.quantity * self.unit_price
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.product.name} x {self.quantity}'
