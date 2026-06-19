from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Property(models.Model):
    name = models.CharField(max_length=120)
    code = models.SlugField(unique=True)
    address = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'properties'

    def __str__(self):
        return self.name


class Floor(models.Model):
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name='floors')
    name = models.CharField(max_length=80)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'name']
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
