"""The live building on the dashboard: who is in which bed, now or on one of
the coming nights, and what has to be done about it."""

import datetime

from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounts.permissions import role_required

from .availability import BLOCKED, BOOKED, HELD, MAINTENANCE, OCCUPIED, STATE_LABELS, nightly_states
from .map_views import MAP_ROLES, floors_json
from .models import Bed

NIGHTS = 14


def _names(beds):
    return ', '.join(f'{bed.room.name} / {bed.label}' for bed in beds)


def _job(title, note, beds, action, url='', post=False, bad=False):
    return {'title': title, 'note': note, 'beds': [bed.pk for bed in beds], 'action': action, 'url': url,
            'post': post, 'bad': bad}


def _stay_job(stay, today):
    beds = ([stay.bed] if stay.bed else []) + list(stay.extra_beds.all())
    owes = stay.payment_status in (stay.PaymentStatus.UNPAID, stay.PaymentStatus.PARTIAL)
    parts = [_names(beds) or 'No bed']
    if stay.checkout_date < today:
        parts.append(f'due {stay.checkout_date:%d %b}'.replace(' 0', ' '))
    if owes:
        parts.append(stay.get_payment_status_display())
    return _job(stay.guest.name, ' · '.join(parts), beds, 'Open', reverse('reception:stay_detail', args=[stay.pk]), bad=owes)


def _booking_job(booking, is_today):
    beds = list(booking.beds.all())
    name = booking.guest.name if booking.guest else 'Guest pending'
    note = _names(beds) or f'No beds chosen · {booking.guest_count} guest{"" if booking.guest_count == 1 else "s"}'
    if beds and booking.guest and is_today:
        return _job(name, note, beds, 'Check in', reverse('bookings:start_checkin', args=[booking.pk]), post=True)
    return _job(name, note, beds, 'Open' if beds else 'Choose beds',
                reverse('bookings:assign_beds', args=[booking.pk]), bad=not beds)


def _jobs(property_obj, stays, beds, day, today):
    """What the desk has to do on ``day``, most urgent first."""
    from bookings.models import Booking

    arriving = Booking.objects.filter(property=property_obj, status=Booking.Status.RESERVED)
    # Someone who has not turned up yet is still expected.
    arriving = arriving.filter(check_in_date__lte=day, checkout_date__gt=day) if day == today else arriving.filter(check_in_date=day)
    arriving = arriving.select_related('guest').prefetch_related('beds__room').order_by('check_in_date', 'pk')
    groups = [
        ('overdue', 'Overdue', [_stay_job(stay, today) for stay in stays if stay.checkout_date < today] if day == today else []),
        ('leaving', 'Leaving', [_stay_job(stay, today) for stay in stays if stay.checkout_date == day]),
        ('arriving', 'Arriving', [_booking_job(booking, day == today) for booking in arriving]),
        ('cleaning', 'To clean', [
            _job(_names([bed]), 'Waiting to be cleaned', [bed], 'Mark ready')
            for bed in beds if bed.status == Bed.Status.CLEANING] if day == today else []),
    ]
    return [{'key': key, 'label': label, 'items': items} for key, label, items in groups]


@role_required(*MAP_ROLES, require_property=True)
@require_GET
def building_data(request):
    from guests.models import GuestStay

    property_obj = request.active_property
    today = timezone.localdate()
    try:
        day = datetime.date.fromisoformat(request.GET.get('day') or today.isoformat())
    except ValueError:
        return JsonResponse({'error': 'Enter a valid date.'}, status=400)
    if not today <= day < today + datetime.timedelta(days=NIGHTS):
        return JsonResponse({'error': f'Choose one of the next {NIGHTS} nights.'}, status=400)

    beds = list(Bed.objects.filter(room__property=property_obj, room__is_active=True).select_related('room').order_by('room__name', 'label'))
    nightly = nightly_states(beds, today, today + datetime.timedelta(days=NIGHTS))
    stays = list(GuestStay.objects.filter(
        property=property_obj, status=GuestStay.Status.APPROVED, checkout_date__lt=today + datetime.timedelta(days=NIGHTS),
    ).select_related('guest', 'bed__room').prefetch_related('extra_beds__room').order_by('checkout_date', 'pk'))
    # Tonight the bed is free again, but until checkout the guest is still in it.
    for stay in stays:
        if stay.checkout_date != today:
            continue
        for bed_id in {stay.bed_id, *(bed.pk for bed in stay.extra_beds.all())} & set(nightly):
            if nightly[bed_id][0]['state'] not in (OCCUPIED, MAINTENANCE, BLOCKED):
                nightly[bed_id][0] = {
                    **nightly[bed_id][0], 'state': OCCUPIED, 'label': STATE_LABELS[OCCUPIED], 'guest': stay.guest.name,
                    'start': stay.check_in_date, 'until': today, 'stay_id': stay.pk, 'booking_id': None, 'lock_id': None}

    index = (day - today).days
    nights = []
    for offset in range(NIGHTS):
        filled = (OCCUPIED,) if offset == 0 else (OCCUPIED, BOOKED, HELD)
        nights.append({
            'date': (today + datetime.timedelta(days=offset)).isoformat(),
            'filled': sum(states[offset]['state'] in filled for states in nightly.values()),
        })
    return JsonResponse({
        'day': day.isoformat(), 'is_now': day == today, 'total': len(beds), 'nights': nights,
        'floors': floors_json(property_obj, {bed_id: states[index] for bed_id, states in nightly.items()}),
        'jobs': _jobs(property_obj, stays, beds, day, today),
    })
