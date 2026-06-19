from builtins import property as property_decorator

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Payment(models.Model):
    class Method(models.TextChoices):
        CASH = 'cash', 'Cash'
        UPI = 'upi', 'UPI'
        CARD = 'card', 'Card'
        ONLINE = 'online', 'Online'

    class Status(models.TextChoices):
        COLLECTED = 'collected', 'Collected'
        REFUNDED = 'refunded', 'Refunded'
        VOID = 'void', 'Void'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='payments')
    guest = models.ForeignKey('guests.Guest', on_delete=models.SET_NULL, null=True, blank=True, related_name='payments')
    stay = models.ForeignKey('guests.GuestStay', on_delete=models.SET_NULL, null=True, blank=True, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    method = models.CharField(max_length=16, choices=Method.choices, default=Method.CASH)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.COLLECTED)
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    collected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    paid_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-paid_at']

    def clean(self):
        if self.amount <= 0:
            raise ValidationError('Amount must be greater than zero.')
        if self.stay and self.stay.property_id != self.property_id:
            raise ValidationError('Payment stay must belong to the same property.')

    def __str__(self):
        return f'{self.property} payment {self.amount}'


class Expense(models.Model):
    class Category(models.TextChoices):
        SUPPLIES = 'supplies', 'Supplies'
        MAINTENANCE = 'maintenance', 'Maintenance'
        LAUNDRY = 'laundry', 'Laundry'
        UTILITIES = 'utilities', 'Utilities'
        STAFF = 'staff', 'Staff'
        OTHER = 'other', 'Other'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='expenses')
    category = models.CharField(max_length=24, choices=Category.choices, default=Category.OTHER)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    paid_to = models.CharField(max_length=140)
    method = models.CharField(max_length=16, choices=Payment.Method.choices, default=Payment.Method.CASH)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    spent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-spent_at']

    def clean(self):
        if self.amount <= 0:
            raise ValidationError('Amount must be greater than zero.')

    def __str__(self):
        return f'{self.get_category_display()} {self.amount}'


class DailyClosing(models.Model):
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='daily_closings')
    business_date = models.DateField()
    cash_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    upi_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    card_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    expense_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    closed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-business_date']
        unique_together = [('property', 'business_date')]

    @property_decorator
    def net_total(self):
        return self.cash_total + self.upi_total + self.card_total - self.expense_total

    def __str__(self):
        return f'{self.property} closing {self.business_date}'
