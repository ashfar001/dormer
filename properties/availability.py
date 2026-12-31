"""Which beds are free for a date range — the one place that decides it.

Ranges are half-open: a bed whose guest leaves on the 5th can be booked from
the 5th. A bed is taken by an approved stay (primary or extra bed), by a
reserved booking holding it, by a lock, or by its own physical status.
"""

import datetime
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from .models import Bed, BedLock

FREE = 'free'
CLEANING = 'cleaning'
OCCUPIED = 'occupied'
BOOKED = 'booked'
HELD = 'held'
LOCKED = 'locked'
MAINTENANCE = 'maintenance'
BLOCKED = 'blocked'

STATE_LABELS = {
    FREE: 'Free',
    CLEANING: 'Cleaning',
    OCCUPIED: 'Occupied',
    BOOKED: 'Booked',
    HELD: 'On hold',
    LOCKED: 'Locked',
    MAINTENANCE: 'Maintenance',
    BLOCKED: 'Blocked',
}

PURPOSE_BOOKING = 'booking'
PURPOSE_CHECKIN = 'checkin'


def _state(state, **extra):
    return {'state': state, 'label': STATE_LABELS[state], 'guest': '', 'start': None, 'until': None,
            'stay_id': None, 'booking_id': None, 'lock_id': None, **extra}


def _claims(beds, start, end, exclude_booking=None, exclude_stay=None, exclude_lock=None):
    """Who holds each bed at any time in ``[start, end)``.

    Returns ``({bed_id: [state dict]}, ids of beds with any approved stay)``.
    """
    from bookings.models import Booking
    from guests.models import GuestStay

    bed_ids = {bed.pk for bed in beds}
    today = timezone.localdate()

    stays = GuestStay.objects.filter(status=GuestStay.Status.APPROVED).filter(
        Q(bed__in=bed_ids) | Q(extra_beds__in=bed_ids)
    ).select_related('guest').prefetch_related('extra_beds').distinct()
    taken = defaultdict(list)
    has_stay = set()
    for stay in stays:
        held = {stay.bed_id, *(bed.pk for bed in stay.extra_beds.all())} & bed_ids
        has_stay |= held
        if exclude_stay is not None and stay.pk == exclude_stay.pk:
            continue
        until = occupied_until(stay, today)
        if stay.check_in_date < end and until > start:
            for bed_id in held:
                taken[bed_id].append(_state(
                    OCCUPIED if stay.check_in_date <= today else BOOKED,
                    guest=stay.guest.name, start=stay.check_in_date, until=until, stay_id=stay.pk,
                ))

    bookings = Booking.objects.filter(
        status=Booking.Status.RESERVED, beds__in=bed_ids, check_in_date__lt=end, checkout_date__gt=start,
    ).select_related('guest').prefetch_related('beds').distinct()
    if exclude_booking is not None:
        bookings = bookings.exclude(pk=exclude_booking.pk)
    for booking in bookings:
        for bed in booking.beds.all():
            if bed.pk in bed_ids:
                taken[bed.pk].append(_state(
                    BOOKED, guest=booking.guest.name if booking.guest else 'Guest pending',
                    start=booking.check_in_date, until=booking.checkout_date, booking_id=booking.pk,
                ))

    locks = BedLock.objects.filter(beds__in=bed_ids, start_date__lt=end, end_date__gt=start).prefetch_related('beds').distinct()
    if exclude_lock is not None:
        locks = locks.exclude(pk=exclude_lock.pk)
    for lock in locks:
        for bed in lock.beds.all():
            if bed.pk in bed_ids:
                taken[bed.pk].append(_state(
                    LOCKED, guest=lock.reason, start=lock.start_date, until=lock.end_date, lock_id=lock.pk))
    return taken, has_stay


def beds_with_guests(beds):
    """Ids of beds a guest is in now, including guests due out today."""
    from guests.models import GuestStay

    ids = {bed.pk for bed in beds}
    staying = GuestStay.objects.filter(status=GuestStay.Status.APPROVED, check_in_date__lte=timezone.localdate())
    return ids & {pk for pair in staying.filter(Q(bed__in=ids) | Q(extra_beds__in=ids)).values_list('bed', 'extra_beds')
                  for pk in pair}


def beds_now(beds):
    """``{bed_id: Bed.Status}`` as things really stand, for counters and lists.

    ``Bed.status`` alone can lag behind: a bed may be marked available with a
    guest in it. Someone due out today is still in the bed; a bed booked or
    locked for tonight counts as reserved, not as free.
    """
    beds = list(beds)
    today = timezone.localdate()
    states = states_for_beds(beds, today, today + datetime.timedelta(days=1))
    guests_in = beds_with_guests(beds)
    as_status = {
        FREE: Bed.Status.AVAILABLE, CLEANING: Bed.Status.CLEANING, OCCUPIED: Bed.Status.OCCUPIED,
        MAINTENANCE: Bed.Status.MAINTENANCE, BLOCKED: Bed.Status.BLOCKED,
    }
    now = {}
    for bed in beds:
        status = as_status.get(states[bed.pk]['state'], Bed.Status.RESERVED)
        if bed.pk in guests_in and status not in (Bed.Status.MAINTENANCE, Bed.Status.BLOCKED):
            status = Bed.Status.OCCUPIED
        now[bed.pk] = status
    return now


def claimed_beds(beds):
    """Ids of beds that someone has now or later: a guest, booking or lock."""
    beds = list(beds)
    taken, _has_stay = _claims(beds, timezone.localdate(), datetime.date.max)
    return {bed_id for bed_id, claims in taken.items() if claims} | beds_with_guests(beds)


def occupied_until(stay, today):
    """A guest who is overdue but not checked out is still in the bed."""
    return stay.checkout_date if stay.checkout_date >= today else today + datetime.timedelta(days=1)


def _bed_state(bed, claims, has_stay, covers_today, ignore_status=False):
    status = None if ignore_status else bed.status
    if status == Bed.Status.MAINTENANCE:
        return _state(MAINTENANCE)
    if status == Bed.Status.BLOCKED:
        return _state(BLOCKED)
    if claims:
        return min(claims, key=lambda item: item['start'])
    if status in (Bed.Status.OCCUPIED, Bed.Status.RESERVED) and covers_today and not has_stay:
        # Marked by hand, or soft-locked mid check-in: no dates to go by.
        return _state(OCCUPIED if status == Bed.Status.OCCUPIED else HELD)
    if status == Bed.Status.CLEANING:
        return _state(CLEANING)
    return _state(FREE)


def states_for_beds(beds, start, end, exclude_booking=None, exclude_stay=None, ignore_status=False, exclude_lock=None):
    """``{bed_id: state dict}`` for ``beds`` over ``[start, end)``.

    ``ignore_status`` skips the physical status — used when extending a stay,
    where the guest is already in the bed.
    """
    beds = list(beds)
    taken, has_stay = _claims(beds, start, end, exclude_booking, exclude_stay, exclude_lock)
    covers_today = start <= timezone.localdate() < end
    return {bed.pk: _bed_state(bed, taken[bed.pk], bed.pk in has_stay, covers_today, ignore_status) for bed in beds}


def nightly_states(beds, start, end):
    """``{bed_id: [state dict per night]}`` — the same rules, night by night."""
    beds = list(beds)
    today = timezone.localdate()
    taken, has_stay = _claims(beds, start, end)
    nights = [start + datetime.timedelta(days=i) for i in range((end - start).days)]
    return {
        bed.pk: [
            _bed_state(bed, [item for item in taken[bed.pk] if item['start'] <= night < item['until']],
                       bed.pk in has_stay, night == today)
            for night in nights
        ]
        for bed in beds
    }


def bed_states(property_obj, start, end, exclude_booking=None, exclude_stay=None):
    beds = Bed.objects.filter(room__property=property_obj, room__is_active=True)
    return states_for_beds(beds, start, end, exclude_booking=exclude_booking, exclude_stay=exclude_stay)


def is_selectable(state, bed, purpose):
    if purpose == PURPOSE_CHECKIN:
        return state['state'] == FREE and bed.status == Bed.Status.AVAILABLE
    return state['state'] in (FREE, CLEANING)


def assert_beds_free(beds, start, end, exclude_booking=None, exclude_stay=None, ignore_status=False, exclude_lock=None):
    """Raise a ValidationError naming the first bed that is taken.

    Call inside a transaction with the Bed rows locked (see ``lock_beds``),
    otherwise two people can pass this check at the same moment.
    """
    beds = list(beds)
    states = states_for_beds(beds, start, end, exclude_booking, exclude_stay, ignore_status, exclude_lock)
    for bed in beds:
        state = states[bed.pk]
        if state['state'] in (FREE, CLEANING):
            continue
        name = f'{bed.room.name} / {bed.label}'
        if state['start']:
            raise ValidationError(
                f'Bed {name} is already {state["label"].lower()} from {state["start"]:%d %b} to '
                f'{state["until"]:%d %b}. Choose another bed or change the dates.'
            )
        raise ValidationError(f'Bed {name} is not available ({state["label"].lower()}).')


def lock_beds(bed_ids):
    """Lock bed rows in one fixed order, so two requests can't deadlock."""
    return list(
        Bed.objects.select_for_update(of=('self',)).select_related('room').filter(pk__in=set(bed_ids)).order_by('pk')
    )
