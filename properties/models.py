from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Property(models.Model):
    name = models.CharField(max_length=120)
    code = models.SlugField(unique=True)
    is_active = models.BooleanField(default=True)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    checkin_radius_meters = models.PositiveIntegerField(default=settings.ATTENDANCE_DEFAULT_RADIUS_METERS, blank=True)
    # A shared password (never stored in plaintext, never hardcoded) that
    # gates sensitive Inventory actions — Add Product and Stock In/Out — on
    # top of the existing admin-only role check. Set from Settings > System
    # by a Property Admin or Super Admin. See Property.set_stock_action_password.
    stock_action_password = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'properties'

    def __str__(self):
        return self.name

    @property
    def has_stock_action_password(self):
        return bool(self.stock_action_password)

    def set_stock_action_password(self, raw_password):
        self.stock_action_password = make_password(raw_password)

    def check_stock_action_password(self, raw_password):
        if not self.stock_action_password or not raw_password:
            return False
        return check_password(raw_password, self.stock_action_password)


class Floor(models.Model):
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='floors')
    name = models.CharField(max_length=80)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name']
        unique_together = [('property', 'name')]

    def __str__(self):
        return f'{self.property} - {self.name}'


class RoomType(models.Model):
    """A named category of room (e.g. "Standard 4 Bed Female Dorm") used to
    group rooms on the Stay Calendar. Purely descriptive/grouping — pricing
    and gender rules still live on Room/Bed, not here.
    """

    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='room_types')
    name = models.CharField(max_length=120)

    class Meta:
        ordering = ['name']
        unique_together = [('property', 'name')]

    def __str__(self):
        return f'{self.property} - {self.name}'


class Room(models.Model):
    class DormGender(models.TextChoices):
        MALE = 'male', 'Male'
        FEMALE = 'female', 'Female'
        MIXED = 'mixed', 'Mixed'

    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='rooms')
    floor = models.ForeignKey(Floor, on_delete=models.SET_NULL, null=True, blank=True, related_name='rooms')
    room_type = models.ForeignKey(RoomType, on_delete=models.SET_NULL, null=True, blank=True, related_name='rooms')
    name = models.CharField(max_length=80)
    dorm_gender = models.CharField(max_length=12, choices=DormGender.choices, default=DormGender.MIXED)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        unique_together = [('property', 'name')]

    def __str__(self):
        return f'{self.property} - {self.name}'

    def allows_guest_gender(self, gender):
        return self.dorm_gender == self.DormGender.MIXED or self.dorm_gender == gender


class Bed(models.Model):
    class Status(models.TextChoices):
        AVAILABLE = 'available', 'Available'
        OCCUPIED = 'occupied', 'Occupied'
        CLEANING = 'cleaning', 'Cleaning'
        MAINTENANCE = 'maintenance', 'Maintenance'
        RESERVED = 'reserved', 'Reserved'
        BLOCKED = 'blocked', 'Blocked'

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name='beds')
    label = models.CharField(max_length=40)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.AVAILABLE)
    reserved_by_session = models.ForeignKey(
        'guests.GuestCheckinSession',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reserved_beds',
    )
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['room__name', 'label']
        unique_together = [('room', 'label')]

    def __str__(self):
        return f'{self.room.name} / {self.label}'

    @property
    def property(self):
        return self.room.property

    def clean(self):
        if self.locked_until and self.locked_until < timezone.now() and self.status == self.Status.RESERVED:
            raise ValidationError('Expired reserved beds should be released before saving.')


class MaintenanceTicket(models.Model):
    """A reported issue against a bed — what "Create ticket" on the
    Maintenance page produces. Opening a ticket blocks the bed
    (``Bed.status`` -> ``MAINTENANCE``); resolving it clears the block.

    Kept separate from ``GuestStayNote`` (note_type=maintenance) because
    that model requires a ``GuestStay`` and most maintenance issues — a
    broken reading light, a jammed locker — are reported against an empty
    bed with no guest currently in it.
    """

    class Priority(models.TextChoices):
        LOW = 'low', 'Low'
        MEDIUM = 'medium', 'Medium'
        HIGH = 'high', 'High'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        RESOLVED = 'resolved', 'Resolved'

    bed = models.ForeignKey(Bed, on_delete=models.CASCADE, related_name='maintenance_tickets')
    description = models.CharField(max_length=280)
    priority = models.CharField(max_length=12, choices=Priority.choices, default=Priority.MEDIUM)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.bed} — {self.get_priority_display()} ({self.get_status_display()})'

    @property
    def property(self):
        return self.bed.room.property

    def resolve(self, user):
        self.status = self.Status.RESOLVED
        self.resolved_by = user
        self.resolved_at = timezone.now()
        self.save(update_fields=['status', 'resolved_by', 'resolved_at'])
        if self.bed.status == Bed.Status.MAINTENANCE:
            self.bed.status = Bed.Status.AVAILABLE
            self.bed.save(update_fields=['status'])
