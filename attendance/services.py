"""Shift rules: location checks, ending shifts, and manager review.

A web app can only read the phone's location while it is open, so leaving is
noticed at the next check rather than at the moment of leaving. Whenever the
real leaving time isn't certain the shift is marked ``needs_review``.
"""

import datetime

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from audit.utils import log_action

from .geo import haversine_distance_meters
from .models import AttendanceRecord

MAX_ACCURACY_M = 100        # a vaguer GPS reading proves nothing
OUTSIDE_MARGIN_M = 30       # past the radius by this much counts as outside
FAR_MARGIN_M = 200          # past the radius by this much ends the shift at once
OUTSIDE_CONFIRM = datetime.timedelta(minutes=2)
CERTAIN_WINDOW = datetime.timedelta(minutes=30)

EndMethod = AttendanceRecord.EndMethod


def open_shift(staff, property_obj):
    return AttendanceRecord.objects.open_shifts().filter(
        staff=staff, property=property_obj,
    ).order_by('-clock_in_at').first()


def distance_to(property_obj, latitude, longitude):
    return round(haversine_distance_meters(latitude, longitude, property_obj.latitude, property_obj.longitude))


def _lock(record):
    return AttendanceRecord.objects.select_for_update(of=('self',)).select_related('property', 'staff').get(pk=record.pk)


def _end(record, at, method, needs_review, request=None, **metadata):
    record.clock_out_at = at
    record.end_method = method
    record.needs_review = needs_review
    record.outside_since = None
    record.save(update_fields=[
        'clock_out_at', 'end_method', 'needs_review', 'outside_since', 'reported_out_at', 'last_inside_at',
        'last_ping_at', 'clock_out_latitude', 'clock_out_longitude', 'clock_out_distance_m',
    ])
    log_action(request, 'attendance.shift_ended', obj=record, property=record.property,
               metadata={'method': method, 'needs_review': needs_review, **metadata})
    return record


@transaction.atomic
def record_ping(record, latitude, longitude, accuracy, request=None):
    """Apply one location check. Returns ``inside``, ``outside``, ``unsure`` or ``ended``."""
    record = _lock(record)
    if record.clock_out_at:
        return 'ended'
    if record.property.latitude is None or record.property.longitude is None:
        return 'unsure'
    now = timezone.now()
    record.last_ping_at = now
    if accuracy is None or accuracy > MAX_ACCURACY_M:
        record.save(update_fields=['last_ping_at'])
        return 'unsure'

    distance = distance_to(record.property, latitude, longitude)
    radius = record.property.checkin_radius_meters
    certain_distance = distance - accuracy
    if distance <= radius:
        record.last_inside_at = now
        record.outside_since = None
        state = 'inside'
    elif certain_distance > radius + OUTSIDE_MARGIN_M:
        far = certain_distance > radius + FAR_MARGIN_M
        confirmed = record.outside_since and now - record.outside_since >= OUTSIDE_CONFIRM
        if far or confirmed:
            left_at = record.last_confirmed_at
            _end(record, left_at, EndMethod.AUTO_LEFT, now - left_at > CERTAIN_WINDOW, request, distance_m=distance)
            return 'ended'
        record.outside_since = record.outside_since or now
        state = 'outside'
    else:
        state = 'unsure'
    record.save(update_fields=['last_ping_at', 'last_inside_at', 'outside_since'])
    return state


def leave_time_range(record):
    """Earliest and latest leaving time a staff member may give."""
    latest = timezone.now()
    following = AttendanceRecord.objects.filter(
        staff=record.staff_id, clock_in_at__gt=record.clock_in_at,
    ).order_by('clock_in_at').values_list('clock_in_at', flat=True).first()
    return record.last_confirmed_at, min(latest, following) if following else latest


def _check_leave_time(record, left_at):
    earliest, latest = leave_time_range(record)
    # Time pickers work in whole minutes, so compare at that precision.
    if left_at < earliest.replace(second=0, microsecond=0) or left_at > latest:
        raise ValidationError(
            f'Choose a time between {timezone.localtime(earliest):%d %b %I:%M %p} and '
            f'{timezone.localtime(latest):%d %b %I:%M %p}.'
        )
    return max(left_at, earliest)


@transaction.atomic
def end_at_property(record, latitude, longitude, distance, request=None):
    record = _lock(record)
    if record.clock_out_at:
        raise ValidationError('This shift has already ended.')
    now = timezone.now()
    record.clock_out_latitude, record.clock_out_longitude = latitude, longitude
    record.clock_out_distance_m = distance
    record.last_inside_at = record.last_ping_at = now
    return _end(record, now, EndMethod.NORMAL, False, request, distance_m=distance)


@transaction.atomic
def end_away(record, left_at, request=None, distance=None):
    record = _lock(record)
    if record.clock_out_at:
        raise ValidationError('This shift has already ended.')
    left_at = _check_leave_time(record, left_at)
    record.reported_out_at = left_at
    record.clock_out_distance_m = distance
    return _end(record, left_at, EndMethod.AWAY, True, request, distance_m=distance)


@transaction.atomic
def report_leave_time(record, left_at, request=None):
    """The staff member answers "When did you leave?" after an automatic end."""
    record = _lock(record)
    if not record.awaiting_leave_time:
        raise ValidationError('This shift no longer needs a leaving time.')
    left_at = _check_leave_time(record, left_at)
    record.reported_out_at = record.clock_out_at = left_at
    record.save(update_fields=['reported_out_at', 'clock_out_at'])
    log_action(request, 'attendance.leave_time_reported', obj=record, property=record.property,
               metadata={'left_at': left_at.isoformat()})
    return record


@transaction.atomic
def review_shift(record, clock_out_at, reviewer, request=None):
    record = _lock(record)
    if not record.needs_review:
        raise ValidationError('This shift has already been reviewed.')
    if clock_out_at < record.clock_in_at.replace(second=0, microsecond=0):
        raise ValidationError('The end time must be after the clock-in time.')
    if clock_out_at > timezone.now():
        raise ValidationError('The end time cannot be in the future.')
    previous = record.clock_out_at
    record.clock_out_at = max(clock_out_at, record.clock_in_at)
    record.needs_review = False
    record.reviewed_by = reviewer
    record.reviewed_at = timezone.now()
    record.save(update_fields=['clock_out_at', 'needs_review', 'reviewed_by', 'reviewed_at'])
    log_action(request, 'attendance.shift_reviewed', obj=record, property=record.property, metadata={
        'from': previous.isoformat() if previous else None, 'to': record.clock_out_at.isoformat(),
    })
    return record


def close_unconfirmed_shifts():
    """End every shift with no check inside the property for too long."""
    cutoff = timezone.now() - datetime.timedelta(hours=settings.ATTENDANCE_AUTO_CLOSE_HOURS)
    stale = Q(last_inside_at__lte=cutoff) | Q(last_inside_at__isnull=True, clock_in_at__lte=cutoff)
    closed = 0
    for record in AttendanceRecord.objects.open_shifts().filter(stale):
        with transaction.atomic():
            record = _lock(record)
            # It may have been confirmed or ended since the query ran.
            if record.clock_out_at or record.last_confirmed_at > cutoff:
                continue
            _end(record, record.last_confirmed_at, EndMethod.AUTO_TIMEOUT, True)
            closed += 1
    return closed


def throttled_close_unconfirmed_shifts():
    """Same sweep, run from page views at most every 5 minutes — the hosted
    setup may have no Celery worker to do it on a schedule."""
    if cache.add('attendance:auto_close_lock', 1, timeout=300):
        return close_unconfirmed_shifts()
    return 0
