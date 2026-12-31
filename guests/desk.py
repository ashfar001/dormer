"""Today at the front desk: who waits, who arrives and who leaves.

One source for the reception page, the receptionist's home page and the
check-in search, so all three show the same people with the same buttons.
"""

from collections import Counter

from django.db.models import Count
from django.utils import timezone

from accounts.permissions import scope_queryset
from bookings.models import Booking

from . import whatsapp
from .billing import outstanding_balances
from .models import GuestCheckinSession, GuestStay

SHOWN = 6


def waiting_checkins(request):
    """Check-ins that only need a look and a bed."""
    return scope_queryset(request, GuestCheckinSession.objects.pending()).filter(
        status=GuestCheckinSession.Status.PENDING_RECEPTION)


def expected_arrivals(request):
    """Booked for today, or earlier and not here yet. Bookings whose check-in
    has been started are among the waiting check-ins instead."""
    today = timezone.localdate()
    started = GuestCheckinSession.objects.pending().filter(booking__isnull=False).values('booking')
    return scope_queryset(request, Booking.objects.filter(
        status=Booking.Status.RESERVED, check_in_date__lte=today, checkout_date__gt=today,
    )).exclude(pk__in=started).select_related('guest', 'room').prefetch_related('beds__room').order_by('check_in_date', 'pk')


def add_balances(stays):
    """What each guest still owes, and the WhatsApp message that fits today best.

    The amount is for the planned nights; checkout adds the ``late_nights``.
    """
    owed = outstanding_balances(stays)
    today = timezone.localdate()
    for stay in stays:
        stay.owes = owed[stay.pk]
        stay.late_nights = max((today - stay.checkout_date).days, 0)
        stay.whatsapp = next(iter(whatsapp.stay_messages(stay, stay.owes)), None)


def desk_today(request, shown=SHOWN):
    today = timezone.localdate()
    waiting = waiting_checkins(request).select_related('guest', 'stay').annotate(
        document_count=Count('documents', distinct=True), photo_count=Count('live_photos', distinct=True)).order_by('created_at')
    arriving = expected_arrivals(request)
    leaving = scope_queryset(request, GuestStay.objects.filter(
        status=GuestStay.Status.APPROVED, checkout_date__lte=today,
    )).select_related('guest', 'property', 'bed__room').prefetch_related('extra_beds__room').order_by('-checkout_date', 'pk')
    leaving_rows = list(leaving[:shown])
    add_balances(leaving_rows)
    return {
        'today': today,
        'waiting': waiting[:30],
        'waiting_count': waiting.count(),
        'arriving': arriving[:shown],
        'arriving_count': arriving.count(),
        'leaving': leaving_rows,
        'leaving_count': leaving.count(),
        'overdue_count': leaving.filter(checkout_date__lt=today).count(),
    }


def usual_prices(property_obj, shown=3):
    """The nightly prices charged most often lately, offered as one tap."""
    recent = GuestStay.objects.filter(
        property=property_obj, status__in=GuestStay.COUNTED_STATUSES, room_price__gt=0,
    ).order_by('-created_at').values_list('room_price', flat=True)[:60]
    return [f'{price.normalize():f}' for price in sorted(price for price, _ in Counter(recent).most_common(shown))]
