"""Role-aware context for the mobile staff dashboard.

This module is presentation-only. Every figure it returns is read back out
of models that already exist (``AttendanceRecord``, ``GuestCheckinSession``,
``GuestStay``, ``Payment``, ``Bed``, ``InventoryItem``, ``LeaveRequest``) —
nothing is written, no permission is widened, and no new business rule
lives here.

Two things the dashboard design asks for have no backing model yet:

- **Shift start/end.** ``AttendanceRecord`` stores actual clock in/out
  times, not a rostered shift, so "Shift" renders the real punch window and
  ``EXPECTED_SHIFT_HOURS`` is only the denominator of the progress bar.
- **Payout.** There is no salary/payout model, so the payroll card shows
  the verifiable work summary (hours, days present, leave) and says plainly
  that payout tracking is not configured. Give ``payroll['payout']`` a dict
  the day a payout model lands and the card fills in without template edits.

Every quick action and task link is filtered through ``_can`` so a staff
member is never shown a tile that would 403 them.
"""

from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from accounts.permissions import ADMIN_ROLES, Role
from attendance.models import AttendanceRecord
from finance.models import Payment
from guests.models import GuestCheckinSession, GuestStay, GuestStayNote
from inventory.models import InventoryItem
from properties.models import Bed

# Display-only denominator for the work-hours progress ring. There is no
# rostered-shift field to read this from yet.
EXPECTED_SHIFT_HOURS = 8

# Which roles may open which area, mirroring the `*_ROLES` tuples on each
# app's views so a tile never links somewhere the user gets a 403 from.
# Admin roles are allowed everywhere (see `_can`).
AREA_ROLES = {
    'reception': (Role.RECEPTIONIST,),
    'bookings': (Role.RECEPTIONIST,),
    'pos': (Role.RECEPTIONIST,),
    'rooms': (Role.RECEPTIONIST,),
    'housekeeping': (Role.RECEPTIONIST,),
    'maintenance': (Role.RECEPTIONIST, Role.STAFF),
    'inventory': (),
    'finance': (Role.ACCOUNTANT,),
    'reports': (Role.ACCOUNTANT,),
    'team': (Role.MANAGER,),
}

# Roles allowed to see money they handled. Everyone else never gets an
# earnings tile rendered at all.
EARNINGS_ROLES = (Role.RECEPTIONIST, Role.ACCOUNTANT)


def _can(user, profile, area):
    if user.is_superuser or profile.role in ADMIN_ROLES:
        return True
    return profile.role in AREA_ROLES.get(area, ())


def _greeting(now):
    hour = now.hour
    if hour < 12:
        return 'Good morning'
    if hour < 17:
        return 'Good afternoon'
    return 'Good evening'


def _minutes_between(start, end):
    return max(0, int((end - start).total_seconds() // 60))


def _hm(minutes):
    """`155` -> `2h 35m`, `0` -> `0h 00m` — short enough for a 4-up card."""
    return f'{minutes // 60}h {minutes % 60:02d}m'


def _attendance_hero(request, rows, now, profile):
    """The one assignment the hero card speaks for: prefer the active
    property, else the only/first one the staff member is assigned to."""
    if not profile.attendance_enabled:
        return {'state': 'disabled'}
    active = getattr(request, 'active_property', None)
    chosen = None
    if active is not None:
        chosen = next((row for row in rows if row['assignment'].property_id == active.pk), None)
    if chosen is None:
        chosen = rows[0] if rows else None
    if chosen is None:
        return {'state': 'unassigned'}

    assignment = chosen['assignment']
    record = chosen['record']
    sessions = chosen.get('sessions', [])
    # A staff member can clock in/out more than once a day, so "worked
    # today" sums every closed session, not just the current/last one.
    closed_minutes = sum(_minutes_between(s.clock_in_at, s.clock_out_at) for s in sessions if s.clock_out_at)
    hero = {
        'assignment': assignment,
        'record': record,
        'sessions': sessions,
        'property': assignment.property,
        'mode': assignment.get_attendance_mode_display(),
        'geofenced': assignment.property.latitude is not None and assignment.property.longitude is not None,
        'radius_m': assignment.property.checkin_radius_meters,
        # A completed earlier session today shouldn't block clocking in
        # again — only an open (unclosed) session should.
        'can_clock_in': record is None or record.clock_out_at is not None,
        'can_clock_out': bool(
            record
            and record.clock_in_at
            and not record.clock_out_at
            and assignment.attendance_mode == assignment.AttendanceMode.CLOCK_IN_OUT
        ),
        'is_stale': bool(record and record.is_stale_open()),
        'is_flagged': bool(record and record.is_flagged_open()),
    }
    if record is None or record.clock_in_at is None:
        hero['state'] = 'out'
        hero['worked_minutes'] = closed_minutes
        return hero
    if record.clock_out_at:
        hero['state'] = 'done'
        hero['worked_minutes'] = closed_minutes
    else:
        hero['state'] = 'in'
        hero['worked_minutes'] = closed_minutes + _minutes_between(record.clock_in_at, now)
        # The template ticks this forward client-side without re-querying.
        hero['clock_in_epoch'] = int(record.clock_in_at.timestamp())
    return hero


def _task(icon, tone, title, meta, priority, url):
    return {'icon': icon, 'tone': tone, 'title': title, 'meta': meta, 'priority': priority, 'url': url}


def _alert(icon, tone, title, detail, action, url):
    return {'icon': icon, 'tone': tone, 'title': title, 'detail': detail, 'action': action, 'url': url}


def _action(icon, tone, label, url):
    return {'icon': icon, 'tone': tone, 'label': label, 'url': url}


def _reception_blocks(scoped, today):
    """Tasks + alerts a receptionist can actually act on, each backed by a
    live count so an empty queue simply drops the row."""
    sessions = scoped(GuestCheckinSession.objects.pending()).filter(
        status=GuestCheckinSession.Status.PENDING_RECEPTION
    )
    stays = scoped(GuestStay.objects.select_related('guest', 'bed', 'bed__room'))
    beds = scoped(Bed.objects.select_related('room'), field='room__property')
    notes = scoped(
        GuestStayNote.objects.select_related('stay', 'stay__guest'),
        field='stay__property',
    )

    pending = sessions.count()
    unassigned = stays.filter(status=GuestStay.Status.APPROVED, bed__isnull=True).count()
    checkouts = stays.filter(checkout_date=today, status=GuestStay.Status.APPROVED).count()
    cleaning = beds.filter(status=Bed.Status.CLEANING).count()
    maintenance = beds.filter(status=Bed.Status.MAINTENANCE).count()

    tasks = []
    if pending:
        tasks.append(_task('user-round-plus', 'primary', 'Check-in Guests',
                           f'{pending} pending', 'high', 'reception:dashboard'))
    if unassigned:
        tasks.append(_task('bed-double', 'success', 'Room Assignments',
                           f'{unassigned} pending', 'medium', 'reception:active_stays'))
    if checkouts:
        tasks.append(_task('log-out', 'warning', 'Checkouts Due',
                           f'{checkouts} today', 'high' if checkouts > 3 else 'medium',
                           'reception:active_stays'))
    if cleaning:
        tasks.append(_task('sparkles', 'warning', 'Room Cleaning Check',
                           f'{cleaning} bed{"s" if cleaning != 1 else ""}', 'medium', 'core:housekeeping'))
    if maintenance:
        tasks.append(_task('wrench', 'primary', 'Maintenance Follow-up',
                           f'{maintenance} bed{"s" if maintenance != 1 else ""}', 'low', 'core:maintenance'))

    alerts = []
    overdue = stays.filter(
        checkout_date__lt=today,
        status=GuestStay.Status.APPROVED,
        payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL],
    ).select_related('guest', 'bed', 'bed__room')
    first_overdue = overdue.first()
    if first_overdue is not None:
        extra = overdue.count() - 1
        bed = first_overdue.bed
        where = f'Bed {bed.label}' if bed else 'No bed assigned'
        detail = (
            f'{where} · was due {first_overdue.checkout_date:%d %b} · '
            f'{first_overdue.get_payment_status_display().lower()}'
        )
        if extra > 0:
            detail += f' · +{extra} more like this'
        alerts.append(_alert(
            'bell-ring', 'danger',
            f'Incomplete checkout by {first_overdue.guest.name}',
            detail, 'Settle', 'reception:active_stays',
        ))
    stale = sessions.filter(live_photos__isnull=True).distinct().count()
    if stale:
        alerts.append(_alert(
            'camera-off', 'warning',
            f'{stale} check-in{"s" if stale != 1 else ""} without a live photo',
            'Identity photo is missing, so approval will be blocked. Capture it from the queue.',
            'Capture', 'reception:dashboard',
        ))
    # No `resolved` flag on notes, so "open" means raised against a stay that
    # is still in-house.
    unresolved = notes.filter(
        note_type=GuestStayNote.NoteType.MAINTENANCE,
        stay__status=GuestStay.Status.APPROVED,
    ).count()
    if unresolved:
        alerts.append(_alert(
            'triangle-alert', 'warning',
            f'{unresolved} open maintenance note{"s" if unresolved != 1 else ""}',
            'Rooms flagged by guests or staff are still waiting on a fix.',
            'Review', 'core:maintenance',
        ))
    return tasks, alerts, {'pending': pending, 'checkouts': checkouts}


def _inventory_blocks(scoped):
    items = scoped(InventoryItem.objects.filter(is_active=True))
    low = items.filter(current_stock__lte=F('low_stock_threshold'), current_stock__gt=0).count()
    out = items.filter(current_stock__lte=0).count()

    tasks = []
    if out:
        tasks.append(_task('package-x', 'danger', 'Restock Sold-out Items',
                           f'{out} item{"s" if out != 1 else ""}', 'high', 'inventory:dashboard'))
    if low:
        tasks.append(_task('package-open', 'warning', 'Low Stock Review',
                           f'{low} item{"s" if low != 1 else ""}', 'medium', 'inventory:dashboard'))

    alerts = []
    if out:
        alerts.append(_alert(
            'package-x', 'danger',
            f'{out} product{"s" if out != 1 else ""} out of stock',
            'These cannot be sold to guests until stock is added.',
            'Add stock', 'inventory:dashboard',
        ))
    return tasks, alerts, {'low': low, 'out': out}


def _finance_blocks(scoped, today):
    stays = scoped(GuestStay.objects.select_related('guest'))
    unpaid = stays.filter(
        status=GuestStay.Status.APPROVED,
        payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL],
    ).count()
    payments = scoped(Payment.objects.filter(status=Payment.Status.COLLECTED))
    closed_today = scoped(Payment.objects.filter(paid_at__date=today)).exists()

    tasks = []
    if unpaid:
        tasks.append(_task('wallet-cards', 'warning', 'Outstanding Balances',
                           f'{unpaid} stay{"s" if unpaid != 1 else ""}', 'high' if unpaid > 5 else 'medium',
                           'finance:payment_list'))
    tasks.append(_task('calculator', 'primary', 'Daily Closing',
                       'End-of-day cash count', 'medium' if closed_today else 'low', 'finance:closing_list'))
    tasks.append(_task('receipt', 'success', 'Record Expenses',
                       'Log today’s spend', 'low', 'finance:expense_list'))

    alerts = []
    if unpaid:
        alerts.append(_alert(
            'circle-alert', 'warning',
            f'{unpaid} stay{"s" if unpaid != 1 else ""} with money outstanding',
            'Guests may check out before paying. Collect or record the balance today.',
            'Collect', 'finance:payment_list',
        ))
    refunds = payments.filter(paid_at__date=today).count()
    return tasks, alerts, {'unpaid': unpaid, 'today_payments': refunds}


def _manager_blocks(request, scoped, today):
    from attendance.models import LeaveRequest, StaffPropertyAssignment

    active = getattr(request, 'active_property', None)
    leaves = LeaveRequest.objects.filter(status=LeaveRequest.Status.PENDING)
    assignments = StaffPropertyAssignment.objects.filter(is_active=True)
    records = AttendanceRecord.objects.filter(date=today)
    if active is not None:
        leaves = leaves.filter(staff__property=active)
        assignments = assignments.filter(property=active)
        records = records.filter(property=active)

    pending_leave = leaves.count()
    expected = assignments.count()
    present = records.filter(clock_in_at__isnull=False).count()
    absent = max(0, expected - present)
    still_in = records.filter(clock_in_at__isnull=False, clock_out_at__isnull=True).count()

    tasks = []
    if pending_leave:
        tasks.append(_task('calendar-clock', 'primary', 'Leave Approvals',
                           f'{pending_leave} pending', 'high', 'attendance:leave_requests'))
    if absent:
        tasks.append(_task('user-round-x', 'warning', 'Team Not Clocked In',
                           f'{absent} of {expected}', 'medium', 'attendance:records'))
    tasks.append(_task('map-pin-check', 'success', 'Attendance Review',
                       f'{present} present today', 'low', 'attendance:records'))

    alerts = []
    if absent:
        alerts.append(_alert(
            'user-round-x', 'warning',
            f'{absent} assigned staff have not clocked in',
            'Shifts may be uncovered right now. Check the roster or contact them.',
            'Open roster', 'attendance:records',
        ))
    if pending_leave:
        alerts.append(_alert(
            'calendar-clock', 'primary',
            f'{pending_leave} leave request{"s" if pending_leave != 1 else ""} awaiting you',
            'Staff cannot plan until these are approved or rejected.',
            'Decide', 'attendance:leave_requests',
        ))
    return tasks, alerts, {'present': present, 'expected': expected, 'still_in': still_in,
                           'pending_leave': pending_leave}


def _quick_actions(user, profile):
    """Only tiles this role can actually open — see AREA_ROLES."""
    actions = []
    if _can(user, profile, 'reception'):
        actions += [
            _action('qr-code', 'primary', 'QR Check-in', 'reception:desk_qr'),
            _action('user-round-plus', 'success', 'Verify Queue', 'reception:dashboard'),
        ]
    if _can(user, profile, 'bookings'):
        actions.append(_action('calendar-plus', 'primary', 'New Walk-in', 'bookings:add_booking'))
    if _can(user, profile, 'pos'):
        actions.append(_action('shopping-cart', 'accent', 'Guest Purchase', 'inventory:guest_purchase'))
    if _can(user, profile, 'rooms'):
        actions.append(_action('bed-double', 'success', 'Room Board', 'properties:rooms_beds'))
    if _can(user, profile, 'inventory'):
        actions += [
            _action('scan-line', 'primary', 'Scan Inventory', 'inventory:dashboard'),
            _action('package-plus', 'accent', 'Add Stock', 'inventory:add_transaction'),
        ]
    if _can(user, profile, 'finance'):
        actions += [
            _action('wallet-cards', 'success', 'Collect Payment', 'finance:add_payment'),
            _action('receipt', 'accent', 'Expenses', 'finance:expense_list'),
            _action('calculator', 'primary', 'Daily Closing', 'finance:closing_list'),
        ]
    if _can(user, profile, 'reports'):
        actions.append(_action('chart-column', 'primary', 'Reports', 'reports:dashboard'))
    if _can(user, profile, 'team'):
        actions += [
            _action('users-round', 'primary', 'Team Attendance', 'attendance:records'),
            _action('calendar-clock', 'warning', 'Approvals', 'attendance:leave_requests'),
            _action('map-pin-plus', 'success', 'Assignments', 'attendance:assignments'),
            _action('wallet', 'accent', 'Payouts', 'attendance:payouts'),
        ]
    if _can(user, profile, 'maintenance'):
        actions.append(_action('wrench', 'warning', 'Maintenance', 'core:maintenance'))
    actions.append(_action('calendar-plus', 'accent', 'Request Leave', 'attendance:request_leave'))
    return actions[:8]


def _payroll(profile, summary, today):
    """Verified work summary for this staff member.

    ``payout`` stays ``None`` until at least one ``StaffPayout`` has been
    recorded for this person — the card renders a "not configured yet" line
    instead of inventing an amount. Once an admin logs a payout, this
    switches to showing what's actually been paid.
    """
    from attendance.models import StaffPayout

    month_start = today.replace(day=1)
    days_present = AttendanceRecord.objects.filter(
        staff=profile, date__gte=month_start, clock_in_at__isnull=False
    ).count()

    payout = None
    all_payouts = StaffPayout.objects.filter(staff=profile)
    latest = all_payouts.order_by('-paid_on').first()
    if latest is not None:
        month_paid = all_payouts.filter(paid_on__gte=month_start).aggregate(total=Sum('amount'))['total'] or 0
        payout = {
            'earned': month_paid,
            'paid': month_paid,
            'last_paid_on': latest.paid_on,
            'pending': 0,
        }

    return {
        'month_label': today.strftime('%B %Y'),
        'month_hours': summary['month_hours'],
        'week_hours': summary['week_hours'],
        'days_present': days_present,
        'leave_taken': summary['leave_taken_this_year'],
        'payout': payout,
    }


def build_context(request, profile):
    """Assemble the whole mobile dashboard for one staff member."""
    from accounts.permissions import scope_queryset
    from attendance.views import attendance_summary

    user = request.user
    now = timezone.localtime()
    today = timezone.localdate()
    summary = attendance_summary(request, leave_limit=4)

    def scoped(queryset, field='property'):
        return scope_queryset(request, queryset, field=field)

    hero = _attendance_hero(request, summary['rows'], now, profile)
    tasks, alerts, stats = [], [], {}

    if _can(user, profile, 'reception'):
        t, a, s = _reception_blocks(scoped, today)
        tasks += t
        alerts += a
        stats |= s
    if _can(user, profile, 'inventory'):
        t, a, s = _inventory_blocks(scoped)
        tasks += t
        alerts += a
        stats |= s
    if _can(user, profile, 'finance'):
        t, a, s = _finance_blocks(scoped, today)
        tasks += t
        alerts += a
        stats |= s
    if _can(user, profile, 'team'):
        t, a, s = _manager_blocks(request, scoped, today)
        tasks += t
        alerts += a
        stats |= s
    if not tasks and _can(user, profile, 'maintenance'):
        beds = scoped(Bed.objects.select_related('room'), field='room__property')
        broken = beds.filter(status=Bed.Status.MAINTENANCE).count()
        if broken:
            tasks.append(_task('wrench', 'warning', 'Maintenance Follow-up',
                               f'{broken} bed{"s" if broken != 1 else ""}', 'medium', 'core:maintenance'))

    # A decided leave request is personal news the staff member should see
    # on their own dashboard regardless of role.
    decided = [leave for leave in summary['recent_leaves'] if leave.decided_at]
    if decided:
        latest = decided[0]
        tone = 'success' if latest.status == latest.Status.APPROVED else 'danger'
        alerts.append(_alert(
            'calendar-check', tone,
            f'Leave {latest.get_status_display().lower()} — {latest.start_date:%d %b} to {latest.end_date:%d %b}',
            latest.decision_note or f'{latest.get_leave_type_display()} leave, {latest.days} day{"s" if latest.days != 1 else ""}.',
            'View', 'attendance:my_attendance',
        ))
    if hero.get('state') == 'unassigned':
        alerts.insert(0, _alert(
            'map-pin-off', 'warning', 'No property assigned for attendance',
            'You cannot clock in until a manager assigns you to a property.',
            'My attendance', 'attendance:my_attendance',
        ))

    order = {'high': 0, 'medium': 1, 'low': 2}
    tasks.sort(key=lambda task: order[task['priority']])

    earnings = None
    if profile.role in EARNINGS_ROLES or _can(user, profile, 'finance'):
        mine = Payment.objects.filter(
            collected_by=user, paid_at__date=today, status=Payment.Status.COLLECTED
        ).aggregate(total=Sum('amount'), count=Count('id'))
        earnings = {'total': mine['total'] or 0, 'count': mine['count'] or 0}

    worked = hero.get('worked_minutes', 0)
    expected_minutes = EXPECTED_SHIFT_HOURS * 60
    return summary | {
        'greeting': _greeting(now),
        'role_label': profile.get_role_display(),
        'role_slug': profile.role,
        'hero': hero,
        'worked_display': _hm(worked),
        'worked_percent': min(100, round(worked / expected_minutes * 100)) if expected_minutes else 0,
        'expected_hours': EXPECTED_SHIFT_HOURS,
        'tasks': tasks,
        'task_count': len(tasks),
        'alerts': alerts,
        'stats': stats,
        'earnings': earnings,
        'payroll': _payroll(profile, summary, today),
        'quick_actions': _quick_actions(user, profile),
        'now': now,
    }
