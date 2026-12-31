"""Rows, bars and guest details for the Stay Calendar page.

Whether a night can be booked always comes from ``availability``; this module
only arranges it for display. A bar runs from the middle of the arrival day to
the middle of the checkout day, so one guest leaving and the next arriving on
the same day both show.
"""

import datetime
from collections import defaultdict

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from .availability import CLEANING, FREE, nightly_states, occupied_until
from .map_layout import floor_key, natural_key, pair_beds
from .models import Bed, BedLock

STAYING = 'staying'
OVERDUE = 'overdue'
BOOKED = 'booked'
PENDING = 'pending'
LEFT = 'left'
LOCKED = 'locked'

KIND_LABELS = {
    STAYING: 'Staying now',
    BOOKED: 'Booked',
    OVERDUE: 'Overdue checkout',
    PENDING: 'Waiting for approval',
    LEFT: 'Checked out',
    LOCKED: 'Locked',
}


def _day(value):
    return f'{value:%d %b}'.lstrip('0')


def _stay_item(stay, today):
    from guests import whatsapp
    from guests.models import GuestStay

    end = stay.checkout_date
    if stay.status == GuestStay.Status.CHECKED_OUT:
        kind = LEFT
        if stay.checked_out_at:  # left early: the bed is free from that day
            end = min(end, timezone.localtime(stay.checked_out_at).date())
    elif stay.status == GuestStay.Status.PENDING:
        kind = PENDING
    elif stay.check_in_date > today:
        kind = BOOKED
    elif stay.checkout_date < today:
        kind = OVERDUE
        end = occupied_until(stay, today)
    else:
        kind = STAYING
    beds = ([stay.bed] if stay.bed else []) + list(stay.extra_beds.all())
    return _item(
        f's{stay.pk}', kind, stay.guest, stay, end, beds, guests=stay.guest_count,
        source=stay.booking_source_label, price=stay.room_price_label, payment=stay.get_payment_status_display(),
        url=reverse('reception:stay_detail', args=[stay.pk]),
        whatsapp=whatsapp.chat_url(stay.guest.mobile_number, f'Hello {stay.guest.name}, this is {stay.property.name}. '),
        type='stay', move_url=reverse('reception:move_stay', args=[stay.pk]) if kind in (STAYING, OVERDUE, BOOKED) else '',
    )


def _booking_item(booking, site):
    from guests import whatsapp

    return _item(
        f'b{booking.pk}', BOOKED, booking.guest, booking, booking.checkout_date, list(booking.beds.all()),
        guests=booking.guest_count, source=booking.get_booking_type_display(),
        whatsapp=whatsapp.booking_url(booking, site),
        price='' if booking.price is None else f'₹{booking.price}', payment='',
        url=reverse('bookings:assign_beds', args=[booking.pk]),
        checkin_url=reverse('bookings:start_checkin', args=[booking.pk]),
        type='booking', move_url=reverse('bookings:move', args=[booking.pk]),
    )


def _lock_item(lock):
    beds = list(lock.beds.all())
    return {
        'key': f'l{lock.pk}', 'kind': LOCKED, 'type': 'lock', 'label': KIND_LABELS[LOCKED],
        'guest': lock.reason or 'Locked', 'phone': '', 'start': lock.start_date, 'checkout': lock.end_date,
        'end': lock.end_date, 'nights': (lock.end_date - lock.start_date).days,
        'when': f'{_day(lock.start_date)} to {_day(lock.end_date)}',
        'beds': [f'{bed.room.name} / {bed.label}' for bed in beds], 'bed_ids': [bed.pk for bed in beds],
        'by': (lock.created_by.get_full_name() or lock.created_by.username) if lock.created_by else '',
        'url': '#', 'move_url': reverse('properties:change_lock', args=[lock.pk]),
        'remove_url': reverse('properties:delete_lock', args=[lock.pk]),
    }


def _item(key, kind, guest, record, end, beds, **extra):
    nights = (record.checkout_date - record.check_in_date).days
    return {
        'key': key, 'kind': kind, 'label': KIND_LABELS[kind],
        'guest': guest.name if guest else 'Guest pending', 'phone': guest.mobile_number if guest else '',
        'start': record.check_in_date, 'checkout': record.checkout_date, 'end': end, 'nights': nights,
        'when': f'{_day(record.check_in_date)} to {_day(record.checkout_date)}',
        'beds': [f'{bed.room.name} / {bed.label}' for bed in beds], 'bed_ids': [bed.pk for bed in beds], **extra,
    }


def _items(rooms, start, end, today, site):
    from bookings.models import Booking
    from guests.models import GuestStay

    in_rooms = Q(bed__room__in=rooms) | Q(extra_beds__room__in=rooms)
    in_view = Q(check_in_date__lt=end, checkout_date__gte=start)
    if start <= today:  # overdue guests are still here, however old their dates
        in_view |= Q(status=GuestStay.Status.APPROVED, checkout_date__lt=today)
    stays = GuestStay.objects.filter(in_rooms & in_view).exclude(status=GuestStay.Status.REJECTED).select_related(
        'guest', 'property', 'bed__room').prefetch_related('extra_beds__room').distinct()
    bookings = Booking.objects.filter(
        status=Booking.Status.RESERVED, beds__room__in=rooms, check_in_date__lt=end, checkout_date__gte=start,
    ).select_related('guest', 'property').prefetch_related('beds__room').distinct()
    items = [_stay_item(stay, today) for stay in stays] + [_booking_item(booking, site) for booking in bookings]
    items += [_lock_item(lock) for lock in BedLock.objects.filter(
        beds__room__in=rooms, start_date__lt=end, end_date__gte=start,
    ).select_related('created_by').prefetch_related('beds__room').distinct()]
    return [item for item in items if item['end'] >= start]


def _bars(items, start, days):
    """Bars for one bed, with ``lane`` 1 for the later of two that clash."""
    end = start + datetime.timedelta(days=days)
    bars = []
    for item in sorted(items, key=lambda item: item['start']):
        first = max((item['start'] - start).days, 0)
        last = min((item['end'] - start).days, days)
        before = item['start'] < start
        after = item['end'] >= end
        left = 0 if before else first + 0.5
        right = days if after else last + 0.5
        if right <= left:
            continue
        clash = [other for other in items if other is not item and LEFT not in (item['kind'], other['kind'])
                 and other['start'] < item['end'] and other['end'] > item['start']]
        bars.append({
            'item': item, 'col_start': first + 1, 'span': last - first,
            'partial_left': before, 'partial_right': item['end'] > end,
            'left': f'{left / days * 100:.3f}', 'width': f'{(right - left) / days * 100:.3f}',
            'overlap': bool(clash), 'lane': 1 if any(bar['item'] in clash for bar in bars) else 0,
        })
    return bars


def build_calendar(rooms, start, days, site=''):
    """``(floors, day summaries, items)`` for ``rooms`` over ``days`` nights.

    ``site`` is this app's address, for the links in guests' messages.
    """
    today = timezone.localdate()
    end = start + datetime.timedelta(days=days)
    dates = [start + datetime.timedelta(days=i) for i in range(days)]
    items = _items(rooms, start, end, today, site)
    by_bed = defaultdict(list)
    for item in items:
        for bed_id in item['bed_ids']:
            by_bed[bed_id].append(item)
    nights = nightly_states([bed for room in rooms for bed in room.beds.all()], start, end)

    free = [0] * days
    total = 0
    floors = []
    # The order they stand in: floor by floor, each lower bunk with its upper.
    rooms = sorted(rooms, key=lambda room: (
        room.property_id, room.floor is None, floor_key(room.floor) if room.floor else (), natural_key(room.name)))
    for room in rooms:
        if not floors or floors[-1]['floor'] != room.floor:
            floors.append({'floor': room.floor, 'rooms': []})
        bed_rows = []
        for bed in [bed for pair in pair_beds(room.beds.all()) for bed in pair if bed]:
            cells = []
            for index, state in enumerate(nights[bed.pk]):
                is_free = state['state'] in (FREE, CLEANING)
                free[index] += is_free
                cells.append({'date': dates[index], 'state': state, 'bookable': is_free and dates[index] >= today})
            total += 1
            bed_rows.append({
                'bed': bed, 'cells': cells, 'capsules': _bars(by_bed[bed.pk], start, days),
                'note': '' if bed.status in (Bed.Status.AVAILABLE, Bed.Status.OCCUPIED) else bed.get_status_display(),
            })
        room_free = [sum(row['cells'][i]['state']['state'] in (FREE, CLEANING) for row in bed_rows) for i in range(days)]
        floors[-1]['rooms'].append({
            'room': room, 'bed_rows': bed_rows,
            'free': [{'date': d, 'count': count, 'full': bool(bed_rows) and not count} for d, count in zip(dates, room_free)],
        })
    summary = [
        {'date': d, 'free': free[i], 'total': total, 'percent': round((total - free[i]) / total * 100) if total else 0}
        for i, d in enumerate(dates)
    ]
    return floors, summary, items


def client_items(items):
    """The same guests for the page's script (dates as text, no beds twice)."""
    return [{**item, 'start': item['start'].isoformat(), 'checkout': item['checkout'].isoformat(),
             'end': item['end'].isoformat()} for item in items]
