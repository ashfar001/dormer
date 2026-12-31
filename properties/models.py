from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone


class Property(models.Model):
    name = models.CharField(max_length=120)
    code = models.SlugField(unique=True)
    is_active = models.BooleanField(default=True)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    # Where guests' UPI payments go: the QR code on the payment screens.
    # db_default: an older version of the site, which doesn't know the column,
    # can still add rows after a rollback.
    upi_id = models.CharField('UPI ID', max_length=100, blank=True, default='', db_default='', validators=[
        RegexValidator(r'^[A-Za-z0-9._-]{2,}@[A-Za-z][A-Za-z0-9]+$', 'Enter a UPI ID like name@bank.'),
    ])
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    checkin_radius_meters = models.PositiveIntegerField(default=settings.ATTENDANCE_DEFAULT_RADIUS_METERS, blank=True)
    # The QR code staff scan at reception (attendance/staff_qr.py), whether they
    # must, and how often their phones ask "Are you at work?" (0 = never).
    attendance_qr_token = models.CharField(max_length=40, blank=True, default='', db_default='')
    attendance_qr_required = models.BooleanField(default=False, db_default=False)
    presence_check_minutes = models.PositiveSmallIntegerField(default=120, db_default=120)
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

    class DoorSide(models.TextChoices):
        TOP = 'top', 'Top'
        RIGHT = 'right', 'Right'
        BOTTOM = 'bottom', 'Bottom'
        LEFT = 'left', 'Left'

    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='rooms')
    floor = models.ForeignKey(Floor, on_delete=models.SET_NULL, null=True, blank=True, related_name='rooms')
    room_type = models.ForeignKey(RoomType, on_delete=models.SET_NULL, null=True, blank=True, related_name='rooms')
    name = models.CharField(max_length=80)
    dorm_gender = models.CharField(max_length=12, choices=DormGender.choices, default=DormGender.MIXED)
    is_active = models.BooleanField(default=True)
    # Where the room sits on the floor map, in floor-grid cells. Null means
    # "not arranged yet" — properties/map_layout.py then places it.
    map_x = models.PositiveSmallIntegerField(null=True, blank=True)
    map_y = models.PositiveSmallIntegerField(null=True, blank=True)
    map_w = models.PositiveSmallIntegerField(null=True, blank=True)
    map_h = models.PositiveSmallIntegerField(null=True, blank=True)
    door_side = models.CharField(max_length=8, choices=DoorSide.choices, default=DoorSide.BOTTOM, db_default=DoorSide.BOTTOM)

    class Meta:
        ordering = ['name']
        unique_together = [('property', 'name')]

    def __str__(self):
        return f'{self.property} - {self.name}'

    def add_beds(self, count, bunks=False):
        """Add beds named after the room ("D1" gives "D1-1", "D1-2" …), using
        the first free numbers. ``bunks`` makes them lower/upper pairs."""
        limit = Bed._meta.get_field('label').max_length
        taken = {label.lower() for label in self.beds.values_list('label', flat=True)}
        beds, number = [], 1
        while len(beds) < count:
            suffix = f'-{number}'
            label = self.name.strip()[:limit - len(suffix)] + suffix
            if label.lower() not in taken:
                tier = Bed.Tier.SINGLE if not bunks else Bed.Tier.UPPER if len(beds) % 2 else Bed.Tier.LOWER
                beds.append(Bed(room=self, label=label, tier=tier))
            number += 1
        return Bed.objects.bulk_create(beds)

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

    class Tier(models.TextChoices):
        SINGLE = 'single', 'Single'
        LOWER = 'lower', 'Lower bunk'
        UPPER = 'upper', 'Upper bunk'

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
    # Position inside the room, in room-grid cells (two per floor-grid cell).
    map_x = models.PositiveSmallIntegerField(null=True, blank=True)
    map_y = models.PositiveSmallIntegerField(null=True, blank=True)
    rotation = models.PositiveSmallIntegerField(choices=[(0, '0°'), (90, '90°')], default=0, db_default=0)
    tier = models.CharField(max_length=8, choices=Tier.choices, default=Tier.SINGLE, db_default=Tier.SINGLE)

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


class BedLock(models.Model):
    """Beds kept free of guests for some nights (repairs, a group on hold …).

    ``end_date`` is the first free day again, like a checkout date. Unlike
    ``Bed.status`` a lock has dates, so the bed can be sold around it. Create
    and move locks only through ``properties.locks``.
    """

    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='bed_locks')
    beds = models.ManyToManyField(Bed, related_name='locks')
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='bed_locks')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['start_date', 'pk']

    def __str__(self):
        return f'{self.reason or "Locked"} ({self.start_date} to {self.end_date})'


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
            from .availability import beds_with_guests

            self.bed.status = Bed.Status.OCCUPIED if beds_with_guests([self.bed]) else Bed.Status.AVAILABLE
            self.bed.save(update_fields=['status'])
