from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

from properties.models import Room


class ChannelIntegration(models.Model):
    class Provider(models.TextChoices):
        BOOKING_COM = 'booking_com', 'Booking.com'
        ZOTEL = 'zotel', 'Zotel.ai'
        WEBSITE = 'website', 'Website'
        WHATSAPP = 'whatsapp', 'WhatsApp'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        ACTIVE = 'active', 'Active'
        PAUSED = 'paused', 'Paused'
        ERROR = 'error', 'Error'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='channel_integrations')
    provider = models.CharField(max_length=24, choices=Provider.choices)
    display_name = models.CharField(max_length=120)
    external_property_id = models.CharField(max_length=120, blank=True)
    api_key_label = models.CharField(max_length=120, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    sync_enabled = models.BooleanField(default=False)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['provider', 'display_name']
        unique_together = [('property', 'provider', 'display_name')]

    def __str__(self):
        return f'{self.get_provider_display()} - {self.display_name}'


class ChannelSyncLog(models.Model):
    class Direction(models.TextChoices):
        IMPORT = 'import', 'Import'
        EXPORT = 'export', 'Export'

    class Status(models.TextChoices):
        SUCCESS = 'success', 'Success'
        WARNING = 'warning', 'Warning'
        FAILED = 'failed', 'Failed'

    integration = models.ForeignKey(ChannelIntegration, on_delete=models.CASCADE, related_name='sync_logs')
    direction = models.CharField(max_length=12, choices=Direction.choices)
    status = models.CharField(max_length=12, choices=Status.choices)
    message = models.CharField(max_length=240)
    records_received = models.PositiveIntegerField(default=0)
    records_processed = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.integration} {self.get_direction_display()} {self.get_status_display()}'


class ChannelReservation(models.Model):
    class Status(models.TextChoices):
        NEW = 'new', 'New'
        MATCHED = 'matched', 'Matched'
        IMPORTED = 'imported', 'Imported'
        CANCELLED = 'cancelled', 'Cancelled'
        ERROR = 'error', 'Error'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='channel_reservations')
    integration = models.ForeignKey(ChannelIntegration, on_delete=models.SET_NULL, null=True, blank=True, related_name='reservations')
    external_id = models.CharField(max_length=140)
    guest_name = models.CharField(max_length=140)
    mobile_number = models.CharField(max_length=30, blank=True)
    check_in_date = models.DateField()
    checkout_date = models.DateField()
    guest_count = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    raw_payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['check_in_date', 'guest_name']
        unique_together = [('integration', 'external_id')]

    def __str__(self):
        return f'{self.guest_name} / {self.external_id}'


class NotificationTemplate(models.Model):
    class Channel(models.TextChoices):
        WHATSAPP = 'whatsapp', 'WhatsApp'
        SMS = 'sms', 'SMS'
        EMAIL = 'email', 'Email'

    class EventType(models.TextChoices):
        OTP = 'otp', 'OTP'
        CHECKIN_APPROVED = 'checkin_approved', 'Check-in approved'
        CHECKOUT_REMINDER = 'checkout_reminder', 'Checkout reminder'
        PAYMENT_RECEIPT = 'payment_receipt', 'Payment receipt'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='notification_templates')
    channel = models.CharField(max_length=16, choices=Channel.choices, default=Channel.WHATSAPP)
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    title = models.CharField(max_length=120)
    body = models.TextField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['event_type', 'channel']
        unique_together = [('property', 'channel', 'event_type')]

    def __str__(self):
        return f'{self.get_event_type_display()} / {self.get_channel_display()}'


class NotificationLog(models.Model):
    class Status(models.TextChoices):
        QUEUED = 'queued', 'Queued'
        SENT = 'sent', 'Sent'
        FAILED = 'failed', 'Failed'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='notification_logs')
    guest = models.ForeignKey('guests.Guest', on_delete=models.SET_NULL, null=True, blank=True, related_name='notification_logs')
    stay = models.ForeignKey('guests.GuestStay', on_delete=models.SET_NULL, null=True, blank=True, related_name='notification_logs')
    channel = models.CharField(max_length=16, choices=NotificationTemplate.Channel.choices)
    recipient = models.CharField(max_length=140)
    message = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    provider_reference = models.CharField(max_length=160, blank=True)
    error_message = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_channel_display()} to {self.recipient}'


class DynamicRateRule(models.Model):
    class AdjustmentType(models.TextChoices):
        FIXED = 'fixed', 'Fixed amount'
        PERCENTAGE = 'percentage', 'Percentage'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='rate_rules')
    name = models.CharField(max_length=140)
    room_gender = models.CharField(max_length=12, choices=Room.DormGender.choices, blank=True)
    date_from = models.DateField()
    date_to = models.DateField()
    base_price = models.DecimalField(max_digits=10, decimal_places=2)
    adjustment_type = models.CharField(max_length=16, choices=AdjustmentType.choices, default=AdjustmentType.FIXED)
    adjustment_value = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    min_occupancy_percent = models.PositiveIntegerField(default=0)
    max_occupancy_percent = models.PositiveIntegerField(default=100)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['date_from', 'name']

    def calculate_rate(self, occupancy_percent=0):
        amount = self.base_price
        if self.min_occupancy_percent <= occupancy_percent <= self.max_occupancy_percent:
            if self.adjustment_type == self.AdjustmentType.PERCENTAGE:
                amount += amount * (self.adjustment_value / Decimal('100'))
            else:
                amount += self.adjustment_value
        return max(amount, Decimal('0'))

    def __str__(self):
        return self.name


class AIReportInsight(models.Model):
    class InsightType(models.TextChoices):
        OCCUPANCY = 'occupancy', 'Occupancy'
        REVENUE = 'revenue', 'Revenue'
        INVENTORY = 'inventory', 'Inventory'
        RISK = 'risk', 'Risk'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='ai_report_insights')
    insight_type = models.CharField(max_length=24, choices=InsightType.choices)
    title = models.CharField(max_length=160)
    summary = models.TextField()
    confidence = models.PositiveIntegerField(default=50)
    status = models.CharField(max_length=24, default='draft')
    generated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-generated_at']

    def __str__(self):
        return self.title
