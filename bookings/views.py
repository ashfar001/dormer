import datetime

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, F, Prefetch, Q, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from core.pagination import paginate
from guests import whatsapp
from guests.desk import usual_prices
from guests.models import Guest, GuestStay, ticket_q
from guests.phones import same_number
from integrations.models import ChannelReservation
from properties.calendar_views import json_error, read_beds_and_dates

from .forms import BookingForm
from .models import Booking
from .services import assign_beds, cancel_booking, mark_booking_no_show, move_booking, start_checkin_from_booking

BOOKING_ROLES = (Role.RECEPTIONIST,)


def _scoped_bookings(request):
    return scope_queryset(request, Booking.objects.select_related('property', 'guest', 'room').prefetch_related('beds__room'))


@role_required(*BOOKING_ROLES)
def dashboard(request):
    today = timezone.localdate()
    all_bookings = _scoped_bookings(request)
    status_filter = request.GET.get('status', '')
    # Who comes next is on top; what is settled follows, latest first.
    waiting = When(status=Booking.Status.RESERVED, then=F('check_in_date'))
    bookings = all_bookings.prefetch_related(
        Prefetch('guest_stays', GuestStay.objects.filter(status__in=GuestStay.COUNTED_STATUSES)),
    ).order_by(Case(waiting, default=None).asc(nulls_last=True), '-check_in_date', '-pk')
    if status_filter in Booking.Status.values:
        bookings = bookings.filter(status=status_filter)
    query = request.GET.get('q', '').strip()
    if query:
        found = Q(guest__name__icontains=query) | Q(guest__mobile_number__icontains=query) | same_number(query, 'guest__mobile_number') | ticket_q(query, 'guest__')
        if query.isdigit():
            found |= Q(pk=int(query))
        bookings = bookings.filter(found)
    channel_reservations = scope_queryset(request, ChannelReservation.objects.select_related('property', 'integration'))
    page = paginate(request, bookings, per_page=30)
    for booking in page:
        if booking.status == Booking.Status.RESERVED:
            booking.whatsapp = whatsapp.booking_url(booking, request.build_absolute_uri('/'))
    return render(request, 'bookings/dashboard.html', {
        'bookings': page,
        'channel_reservations': channel_reservations[:40],
        'status_filter': status_filter,
        'query': query,
        'today': today,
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


@xframe_options_sameorigin
@role_required(*BOOKING_ROLES, require_property=True)
def add_booking(request):
    """The full form. ``?panel=1`` is the same form inside the Stay Calendar's
    overlay: no menus, and a short "saved" page instead of a redirect."""
    property_obj = request.active_property
    panel = bool(request.GET.get('panel'))
    if request.method == 'POST':
        form = BookingForm(request.POST, property=property_obj)
        if form.is_valid():
            try:
                booking = _create_booking(request, form, property_obj)
            except ValidationError as exc:
                # Someone else may have taken a bed while the form was open.
                form.add_error(None, exc.messages)
            else:
                if panel:
                    return render(request, 'bookings/panel_done.html', {
                        'message': f'{booking.guest.name} is booked.' if booking.guest else 'Booking saved.'})
                if form.is_new_guest:
                    messages.success(request, f'Booking created and {booking.guest.name} registered (ticket {booking.guest.ticket_code}).')
                else:
                    messages.success(request, 'Booking created.')
                return redirect('bookings:dashboard')
    else:
        # The Room Map links here with beds and dates already chosen.
        bed_ids = [int(pk) for pk in request.GET.get('beds', '').split(',') if pk.isdigit()]
        initial = {
            name: request.GET[key] for name, key in (('check_in_date', 'check_in'), ('checkout_date', 'checkout'))
            if _is_date(request.GET.get(key))
        }
        if bed_ids:
            initial.update(beds=bed_ids, guest_count=len(bed_ids))
        initial.setdefault('check_in_date', timezone.localdate().isoformat())
        first = datetime.date.fromisoformat(initial['check_in_date'])
        initial.setdefault('checkout_date', (first + datetime.timedelta(days=1)).isoformat())
        form = BookingForm(property=property_obj, initial=initial)
    chosen = str(form['guest'].value() or '')
    chosen_guest = Guest.objects.filter(pk=chosen).first() if chosen.isdigit() else None
    if form.is_bound and form['guest_mode'].value() != BookingForm.GUEST_MODE_NEW:
        guest_state = 'known' if chosen_guest else 'later'
    else:
        guest_state = 'new'
    return render(request, 'bookings/booking_form.html', {
        'form': form,
        'panel': panel,
        'selected_bed_ids': [int(pk) for pk in (form['beds'].value() or []) if str(pk).isdigit()],
        'guest_state': guest_state,
        'chosen_guest': chosen_guest if guest_state == 'known' else None,
        'usual_prices': usual_prices(property_obj),
    })


@role_required(*BOOKING_ROLES, require_property=True)
@require_POST
def quick_booking(request):
    """The calendar's short form: a name, a number and the beds just picked."""
    name, mobile = request.POST.get('name', '').strip(), request.POST.get('mobile', '').strip()
    beds = request.POST.getlist('beds')
    if not beds:
        return json_error('Choose at least one bed.')
    data = {
        'guest_mode': BookingForm.GUEST_MODE_NEW, 'new_guest_name': name, 'new_guest_mobile': mobile,
        'new_guest_gender': request.POST.get('gender', ''), 'new_guest_nationality': 'India',
        'booking_type': Booking.BookingType.MANUAL, 'check_in_date': request.POST.get('start', ''),
        'checkout_date': request.POST.get('end', ''), 'guest_count': len(beds),
        'price': request.POST.get('price', ''), 'notes': '', 'beds': beds,
    }
    known = Guest.objects.filter(same_number(mobile)).first() if mobile else None
    if known:
        if known.name.casefold() != name.casefold():
            return json_error(f'This number belongs to {known.name}. Use that name, or enter another number.')
        data.update(guest_mode=BookingForm.GUEST_MODE_EXISTING, guest=known.pk)
    form = BookingForm(data, property=request.active_property)
    if not form.is_valid():
        return json_error(next(iter(form.errors.values()))[0])
    if form.cleaned_data['check_in_date'] < timezone.localdate():
        return json_error('Choose today or a later day.')
    try:
        booking = _create_booking(request, form, request.active_property)
    except ValidationError as exc:
        return json_error(exc.messages[0])
    return JsonResponse({'ok': True, 'message': f'{booking.guest.name} is booked.'})


@role_required(*BOOKING_ROLES)
@require_POST
def move(request, pk):
    booking = get_object_or_404(_scoped_bookings(request), pk=pk)
    try:
        beds, start, end = read_beds_and_dates(request.POST)
        booking = move_booking(booking, beds, start, end, request.user, request)
    except ValidationError as exc:
        return json_error(exc.messages[0])
    return JsonResponse({'ok': True, 'message': f'{booking.guest.name if booking.guest else "Booking"} moved.'})


def _is_date(value):
    try:
        datetime.date.fromisoformat(value or '')
    except ValueError:
        return False
    return True


@transaction.atomic
def _create_booking(request, form, property_obj):
    booking = form.save(commit=False)
    if form.is_new_guest:
        booking.guest = form.create_new_guest()
    booking.property = property_obj
    booking.created_by = request.user
    booking.full_clean()
    booking.save()
    beds = form.cleaned_data['beds']
    if beds:
        assign_beds(booking, [bed.pk for bed in beds], request.user, request)
    return booking


@role_required(*BOOKING_ROLES)
def assign_booking_beds(request, pk):
    booking = get_object_or_404(_scoped_bookings(request), pk=pk)
    selected = list(booking.beds.values_list('pk', flat=True))
    if booking.status != Booking.Status.RESERVED:
        messages.error(request, 'Beds can only be changed on a reserved booking.')
        return redirect('bookings:dashboard')
    if request.method == 'POST':
        selected = [int(pk) for pk in request.POST.getlist('beds') if pk.isdigit()]
        try:
            assign_beds(booking, selected, request.user, request)
            messages.success(request, 'Beds saved.' if selected else 'Beds removed from this booking.')
            return redirect('bookings:dashboard')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    return render(request, 'bookings/assign_beds.html', {'booking': booking, 'selected_bed_ids': selected})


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
        return redirect(f'{reverse("reception:checkin_detail", args=[session.pk])}?bed=1')
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect('bookings:dashboard')
