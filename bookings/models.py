from django.db import models


class Booking(models.Model):
    class BookingType(models.TextChoices):
        WALK_IN = 'walk_in', 'Walk-in'
        WEBSITE = 'website', 'Website booking'
        BOOKING_COM = 'booking_com', 'Booking.com'
        OTA = 'ota', 'OTA'
        MANUAL = 'manual', 'Manual reservation'

    class Status(models.TextChoices):
        RESERVED = 'reserved', 'Reserved'
        CHECKED_IN = 'checked_in', 'Checked-in'
        CHECKED_OUT = 'checked_out', 'Checked-out'
        CANCELLED = 'cancelled', 'Cancelled'
        NO_SHOW = 'no_show', 'No-show'

    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='bookings')
    guest = models.ForeignKey('guests.Guest', on_delete=models.SET_NULL, null=True, blank=True, related_name='bookings')
    booking_type = models.CharField(max_length=24, choices=BookingType.choices, default=BookingType.WALK_IN)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.RESERVED)
    check_in_date = models.DateField()
    checkout_date = models.DateField()
    guest_count = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.get_booking_type_display()} - {self.check_in_date}'
