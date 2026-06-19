from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from integrations.models import ChannelReservation

from .models import Booking


def _staff_property(user):
    profile = getattr(user, 'staff_profile', None)
    return getattr(profile, 'property', None)


@login_required
def dashboard(request):
    property_obj = _staff_property(request.user)
    bookings = Booking.objects.select_related('property', 'guest')
    channel_reservations = ChannelReservation.objects.select_related('property', 'integration')
    if property_obj and not request.user.is_superuser:
        bookings = bookings.filter(property=property_obj)
        channel_reservations = channel_reservations.filter(property=property_obj)
    return render(request, 'bookings/dashboard.html', {
        'bookings': bookings[:40],
        'channel_reservations': channel_reservations[:40],
    })
