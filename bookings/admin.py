from django.contrib import admin

from .models import Booking


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ('property', 'guest', 'booking_type', 'status', 'check_in_date', 'checkout_date', 'guest_count')
    list_filter = ('property', 'booking_type', 'status')
    search_fields = ('guest__name', 'guest__mobile_number')
