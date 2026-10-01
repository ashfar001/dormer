from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from core.pagination import paginate
from integrations.models import ChannelReservation

from .forms import BookingForm
from .models import Booking
from .services import cancel_booking, mark_booking_no_show, start_checkin_from_booking

BOOKING_ROLES = (Role.RECEPTIONIST,)


def _scoped_bookings(request):
    return scope_queryset(request, Booking.objects.select_related('property', 'guest', 'room'))


@role_required(*BOOKING_ROLES)
def dashboard(request):
    today = timezone.localdate()
    all_bookings = _scoped_bookings(request)
    status_filter = request.GET.get('status', '')
    bookings = all_bookings.order_by('-created_at')
    if status_filter in Booking.Status.values:
        bookings = bookings.filter(status=status_filter)
    channel_reservations = scope_queryset(request, ChannelReservation.objects.select_related('property', 'integration'))
    return render(request, 'bookings/dashboard.html', {
        'bookings': paginate(request, bookings, per_page=30),
        'channel_reservations': channel_reservations[:40],
        'status_filter': status_filter,
        'status_choices': Booking.Status.choices,
        'arrivals_today_count': all_bookings.filter(check_in_date=today).exclude(
            status__in=[Booking.Status.CANCELLED, Booking.Status.NO_SHOW],
        ).count(),
        'awaiting_checkin_count': all_bookings.filter(status=Booking.Status.RESERVED).count(),
        'pending_channel_count': channel_reservations.filter(status=ChannelReservation.Status.NEW).count(),
        'unpriced_count': all_bookings.filter(price__isnull=True).exclude(
            status__in=[Booking.Status.CANCELLED, Booking.Status.NO_SHOW],
        ).count(),
    })


@role_required(*BOOKING_ROLES, require_property=True)
def add_booking(request):
    property_obj = request.active_property
    form = BookingForm(request.POST or None, property=property_obj)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            booking = form.save(commit=False)
            if form.is_new_guest:
                booking.guest = form.create_new_guest()
            booking.property = property_obj
            booking.created_by = request.user
            booking.full_clean()
            booking.save()
        if form.is_new_guest:
            messages.success(request, f'Booking created and {booking.guest.name} registered (ticket {booking.guest.ticket_code}).')
        else:
            messages.success(request, 'Booking created.')
        return redirect('bookings:dashboard')
    return render(request, 'bookings/booking_form.html', {'form': form})


@role_required(*BOOKING_ROLES)
@require_POST
def cancel(request, pk):
    booking = get_object_or_404(_scoped_bookings(request), pk=pk)
    try:
        cancel_booking(booking, request.user, request.POST.get('reason', ''), request)
        messages.success(request, 'Booking cancelled.')
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    return redirect('bookings:dashboard')


@role_required(*BOOKING_ROLES)
@require_POST
def mark_no_show(request, pk):
    booking = get_object_or_404(_scoped_bookings(request), pk=pk)
    try:
        mark_booking_no_show(booking, request.user, request)
        messages.success(request, 'Booking marked as no-show.')
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    return redirect('bookings:dashboard')


@role_required(*BOOKING_ROLES)
@require_POST
def start_checkin(request, pk):
    booking = get_object_or_404(_scoped_bookings(request), pk=pk)
    try:
        session = start_checkin_from_booking(booking, request.user, request)
        return redirect('reception:checkin_detail', pk=session.pk)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect('bookings:dashboard')
