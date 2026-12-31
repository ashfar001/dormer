"""Who is at work right now, for the manager's "Who is here" page.

A website can't look at a closed phone, so "here" means: the phone was at the
property at the last check, and that was recent enough.
"""

import datetime

from django.utils import timezone

from .models import AttendanceRecord, LeaveRequest, PushSubscription, StaffPropertyAssignment

ANSWER_TIME = datetime.timedelta(minutes=10)
USUAL_INTERVAL = datetime.timedelta(minutes=120)

# state: (order on the page, colour, label)
STATES = {
    'missing': (0, 'bad', 'Did not answer'),
    'away': (1, 'bad', 'Away from the property'),
    'unclear': (2, 'warn', 'Location not clear'),
    'unsure': (3, 'warn', 'Not checked lately'),
    'waiting': (4, 'info', 'Asked, waiting'),
    'here': (5, 'good', 'Here'),
    'leave': (6, '', 'On leave'),
    'out': (7, '', 'Not working'),
}


def shift_state(record, now=None):
    """The state of an open shift: one of the first six in STATES."""
    now = now or timezone.now()
    if record.outside_since:
        return 'away'
    confirmed, asked = record.last_confirmed_at, record.last_reminder_at
    if asked and asked > confirmed:
        if record.last_ping_at and record.last_ping_at >= asked:
            return 'unclear'
        return 'waiting' if now - asked < ANSWER_TIME else 'missing'
    interval = datetime.timedelta(minutes=record.property.presence_check_minutes) or USUAL_INTERVAL
    return 'here' if now - confirmed <= interval + ANSWER_TIME else 'unsure'


def board(assignments):
    """One row per active assignment, those needing attention first."""
    now, today = timezone.now(), timezone.localdate()
    assignments = list(assignments.filter(is_active=True, property__is_active=True).select_related('staff__user', 'property'))
    staff_ids = {a.staff_id for a in assignments}
    records = AttendanceRecord.objects.filter(staff__in=staff_ids).select_related('property')
    open_records = {(r.staff_id, r.property_id): r for r in records.open_shifts().order_by('clock_in_at')}
    todays = {(r.staff_id, r.property_id): r for r in records.filter(date=today).order_by('clock_in_at')}
    on_leave = set(LeaveRequest.objects.filter(
        staff__in=staff_ids, status=LeaveRequest.Status.APPROVED, start_date__lte=today, end_date__gte=today,
    ).values_list('staff_id', flat=True))
    reachable = set(PushSubscription.objects.filter(staff__in=staff_ids).values_list('staff_id', flat=True))
    rows = []
    for assignment in assignments:
        key = (assignment.staff_id, assignment.property_id)
        record = open_records.get(key)
        last = todays.get(key)
        if record:
            state = shift_state(record, now)
        else:
            state = 'leave' if assignment.staff_id in on_leave and not last else 'out'
        order, tone, label = STATES[state]
        rows.append({
            'staff': assignment.staff, 'property': assignment.property, 'record': record, 'last': last,
            'single': assignment.attendance_mode == StaffPropertyAssignment.AttendanceMode.SINGLE_CHECKIN,
            'state': state, 'order': order, 'tone': tone, 'label': label,
            'reachable': assignment.staff_id in reachable,
        })
    rows.sort(key=lambda row: (row['order'], row['staff'].user.get_username().lower()))
    return rows
