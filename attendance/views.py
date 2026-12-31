import datetime
import json
import math
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import StaffProfile
from accounts.permissions import Role, is_admin_role, is_global_admin, role_required, scope_queryset
from audit.utils import log_action
from core.dates import parse_day
from core.pagination import paginate
from properties.models import Property

from .forms import (
    AttendanceRecordForm,
    LeaveDecisionForm,
    LeaveRequestForm,
    StaffPayoutForm,
    StaffPropertyAssignmentForm,
)
from .models import AttendanceRecord, LeaveRequest, PushSubscription, StaffPayout, StaffPropertyAssignment
from .notifications import ask_if_here, send_test_push
from .presence import board, shift_state
from .services import (
    distance_to,
    end_at_property,
    end_away,
    leave_time_range,
    open_shift,
    record_ping,
    report_leave_time,
    review_shift,
    throttled_close_unconfirmed_shifts,
)
from .staff_qr import new_code, picture, scan_missing, was_scanned

ATTENDANCE_MANAGE_ROLES = (Role.MANAGER,)


def _property_queryset(request):
    if is_global_admin(request.user):
        return Property.objects.all()
    return Property.objects.filter(pk=request.active_property.pk)


def _staff_queryset(request):
    return scope_queryset(request, StaffProfile.objects.select_related('user'))


@role_required(*ATTENDANCE_MANAGE_ROLES)
def assignments(request):
    assignments_qs = scope_queryset(request, StaffPropertyAssignment.objects.select_related('staff__user', 'property'))
    return render(request, 'attendance/assignment_list.html', {'assignments': assignments_qs})


@role_required(*ATTENDANCE_MANAGE_ROLES)
def add_assignment(request):
    form = StaffPropertyAssignmentForm(
        request.POST or None,
        staff_queryset=_staff_queryset(request),
        property_queryset=_property_queryset(request),
    )
    if request.method == 'POST' and form.is_valid():
        assignment = form.save(commit=False)
        assignment.assigned_by = request.user
        assignment.save()
        log_action(request, 'attendance.assignment_created', obj=assignment, property=assignment.property)
        messages.success(request, f'{assignment.staff.user.username} assigned to {assignment.property.name}.')
        return redirect('attendance:assignments')
    return render(request, 'attendance/assignment_form.html', {'form': form, 'title': 'Add Staff Assignment'})


@role_required(*ATTENDANCE_MANAGE_ROLES)
def edit_assignment(request, pk):
    assignment = get_object_or_404(
        scope_queryset(request, StaffPropertyAssignment.objects.select_related('staff__user', 'property')), pk=pk
    )
    form = StaffPropertyAssignmentForm(
        request.POST or None,
        instance=assignment,
        staff_queryset=_staff_queryset(request),
        property_queryset=_property_queryset(request),
    )
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'attendance.assignment_updated', obj=assignment, property=assignment.property)
        messages.success(request, f'Assignment for {assignment.staff.user.username} updated.')
        return redirect('attendance:assignments')
    return render(request, 'attendance/assignment_form.html', {'form': form, 'title': f'Edit Assignment — {assignment.staff.user.username}'})


@role_required(*ATTENDANCE_MANAGE_ROLES)
@require_POST
def deactivate_assignment(request, pk):
    assignment = get_object_or_404(
        scope_queryset(request, StaffPropertyAssignment.objects.select_related('staff__user', 'property')), pk=pk
    )
    assignment.is_active = False
    assignment.save(update_fields=['is_active'])
    log_action(request, 'attendance.assignment_deactivated', obj=assignment, property=assignment.property)
    messages.success(request, f'Assignment for {assignment.staff.user.username} deactivated.')
    return redirect('attendance:assignments')


@role_required(*ATTENDANCE_MANAGE_ROLES)
@require_POST
def test_push_notification(request, staff_pk):
    """Manager-facing "Test notification" button on the Assignments page —
    sends a one-off push to a staff member's saved devices, bypassing the
    attendance-session logic, so a subscription/VAPID setup can be checked
    without waiting for a real session to go stale."""
    staff = get_object_or_404(_staff_queryset(request), pk=staff_pk)
    result = send_test_push(staff)
    return JsonResponse(result, status=200 if result['ok'] else 400)


def _filtered_records(request):
    """Date-range filter for the records list/export.

    ``date_from``/``date_to`` support "this day to this day"; a single
    ``date`` (still accepted for old links/bookmarks) filters one exact
    day, same as setting both ends to it.
    """
    records_qs = scope_queryset(request, AttendanceRecord.objects.select_related('staff__user', 'property'))
    single_date = parse_day(request.GET.get('date'))
    date_from = parse_day(request.GET.get('date_from'), single_date)
    date_to = parse_day(request.GET.get('date_to'), single_date)
    if date_from:
        records_qs = records_qs.filter(date__gte=date_from)
    if date_to:
        records_qs = records_qs.filter(date__lte=date_to)
    return records_qs, date_from, date_to


def _records_summary(records_qs):
    """Total hours + per-day coverage for whatever range is selected —
    "how much work is covered per day" without opening the Excel export."""
    total_hours = 0
    daily = {}
    for record in records_qs:
        hours = record.hours_worked() or 0
        total_hours += hours
        day = daily.setdefault(record.date, {'hours': 0, 'staff': set()})
        day['hours'] += hours
        if record.clock_in_at:
            day['staff'].add(record.staff_id)
    daily_rows = [
        {'date': day, 'hours': round(data['hours'], 1), 'staff_count': len(data['staff'])}
        for day, data in sorted(daily.items(), reverse=True)
    ]
    return {
        'total_hours': round(total_hours, 1),
        'days_covered': len(daily),
        'daily_rows': daily_rows,
    }


@role_required(*ATTENDANCE_MANAGE_ROLES)
def records(request):
    throttled_close_unconfirmed_shifts()
    records_qs, date_from, date_to = _filtered_records(request)
    records_qs = records_qs.order_by('-date')
    # Only worth aggregating once a range is actually chosen — otherwise
    # this would silently summarize "all records ever" by default.
    summary = _records_summary(records_qs[:2000]) if (date_from or date_to) else None
    return render(request, 'attendance/record_list.html', {
        'records': records_qs[:200],
        'date_from': date_from,
        'date_to': date_to,
        'summary': summary,
    })


def _is_own_record(request, record):
    """True when this manager may not confirm the record because it's theirs."""
    return record.staff.user_id == request.user.pk and not is_global_admin(request.user)


@role_required(*ATTENDANCE_MANAGE_ROLES)
def edit_record(request, pk):
    record = get_object_or_404(scope_queryset(request, AttendanceRecord.objects.select_related('staff__user', 'property')), pk=pk)
    if record.needs_review and _is_own_record(request, record):
        messages.error(request, 'Another manager or an admin must confirm your own shift.')
        return redirect('attendance:records')
    was_open = record.clock_out_at is None
    form = AttendanceRecordForm(request.POST or None, instance=record)
    if request.method == 'POST':
        if not request.user.check_password(request.POST.get('confirm_password', '')):
            messages.error(request, 'Incorrect password — attendance record was not changed.')
        elif form.is_valid():
            record = form.save(commit=False)
            if record.clock_out_at:
                if was_open:
                    record.end_method = AttendanceRecord.EndMethod.MANAGER
                if was_open or record.needs_review:
                    record.reviewed_by = request.user
                    record.reviewed_at = timezone.now()
            else:
                # Reopened: count from now, or the sweep would end it again.
                record.end_method = ''
                record.last_inside_at = timezone.now()
            record.needs_review = False
            record.save()
            log_action(request, 'attendance.record_updated', obj=record, property=record.property)
            messages.success(request, f'Attendance record updated for {record.staff.user.username} on {record.date:%d %b %Y}.')
            return redirect('attendance:records')
    return render(request, 'attendance/record_form.html', {'form': form, 'record': record})


@role_required(*ATTENDANCE_MANAGE_ROLES)
@require_POST
def delete_record(request, pk):
    record = get_object_or_404(scope_queryset(request, AttendanceRecord.objects.select_related('staff__user', 'property')), pk=pk)
    if not request.user.check_password(request.POST.get('confirm_password', '')):
        messages.error(request, 'Incorrect password — attendance record was not deleted.')
        return redirect('attendance:edit_record', pk=pk)
    log_action(request, 'attendance.record_deleted', obj=record, property=record.property,
               metadata={'date': str(record.date), 'staff': record.staff.user.username})
    staff_username = record.staff.user.username
    record_date = record.date
    record.delete()
    messages.success(request, f'Attendance record for {staff_username} on {record_date:%d %b %Y} deleted.')
    return redirect('attendance:records')


@role_required(*ATTENDANCE_MANAGE_ROLES)
def records_export(request):
    from reports.excel import render_workbook_xlsx

    records_qs, date_from, date_to = _filtered_records(request)
    records_qs = records_qs.order_by('-date')
    if date_from and date_to and date_from == date_to:
        subtitle = f'Date: {date_from}'
    elif date_from or date_to:
        subtitle = f'{date_from or "the beginning"} to {date_to or "today"}'
    else:
        subtitle = 'All dates'

    detail_rows = []
    total_hours = 0
    for record in records_qs[:5000]:
        hours = record.hours_worked()
        total_hours += hours or 0
        detail_rows.append([
            record.date.strftime('%Y-%m-%d'),
            record.staff.user.username,
            record.property.name,
            timezone.localtime(record.clock_in_at).strftime('%I:%M %p') if record.clock_in_at else '',
            timezone.localtime(record.clock_out_at).strftime('%I:%M %p') if record.clock_out_at else '',
            round(hours, 2) if hours else '',
            record.get_end_method_display(),
            'To confirm' if record.needs_review else '',
        ])

    summary = _records_summary(records_qs[:5000])
    daily_rows = [[row['date'].strftime('%Y-%m-%d'), row['hours'], row['staff_count']] for row in summary['daily_rows']]

    return render_workbook_xlsx(
        'attendance-records.xlsx',
        [
            {
                'name': 'Attendance Records',
                'subtitle': subtitle,
                'headers': ['Date', 'Staff', 'Property', 'Clock In', 'Clock Out', 'Hours', 'How it ended', 'Status'],
                'rows': detail_rows,
                'totals_row': ['', '', '', '', 'Total', round(total_hours, 2), '', ''],
            },
            {
                'name': 'Daily Totals',
                'subtitle': f'{subtitle} — how much work was covered each day',
                'headers': ['Date', 'Total Hours', 'Staff Clocked In'],
                'rows': daily_rows,
                'totals_row': ['Total', round(total_hours, 2), ''],
            },
        ],
        workbook_title='Attendance Records',
    )


def attendance_summary(request, leave_limit=10):
    """Today's clock-in/out status, hours worked, and leave summary for the
    logged-in staff member — shared by `my_attendance` and any other page
    that embeds the same widget (e.g. the staff dashboard)."""
    throttled_close_unconfirmed_shifts()
    profile = getattr(request.user, 'staff_profile', None)
    today = timezone.localdate()
    week_start = today - timezone.timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    if profile is None:
        assignments_qs = StaffPropertyAssignment.objects.none()
        today_sessions = {}
        open_records = {}
        week_hours = month_hours = 0
        recent_leaves = LeaveRequest.objects.none()
        leave_taken_this_year = 0
        unconfirmed = []
    else:
        assignments_qs = StaffPropertyAssignment.objects.select_related('property').filter(staff=profile, is_active=True)
        # A staff member can clock in/out more than once a day, so each
        # property can have several sessions for today, not just one record.
        today_sessions = {}
        for record in AttendanceRecord.objects.filter(staff=profile, date=today).order_by('clock_in_at'):
            today_sessions.setdefault(record.property_id, []).append(record)
        # A night shift's record still has clock_out_at unset after the
        # date rolls over — keyed only by date=today, that shift would
        # vanish from "current status" the moment midnight passes even
        # though the staff member never clocked out. An open record (any
        # date) always takes priority as "the current session".
        open_records = {
            r.property_id: r
            for r in AttendanceRecord.objects.open_shifts().filter(staff=profile)
        }

        def _total_hours(since):
            total = 0
            for record in AttendanceRecord.objects.filter(staff=profile, date__gte=since, clock_out_at__isnull=False):
                total += record.hours_worked() or 0
            return round(total, 1)

        week_hours = _total_hours(week_start)
        month_hours = _total_hours(month_start)
        recent_leaves = LeaveRequest.objects.filter(staff=profile)[:leave_limit]
        leave_taken_this_year = sum(
            leave.days for leave in LeaveRequest.objects.filter(
                staff=profile, status=LeaveRequest.Status.APPROVED, start_date__year=today.year,
            )
        )
        unconfirmed = [
            {'record': record, 'range': leave_time_range(record)}
            for record in AttendanceRecord.objects.filter(staff=profile, needs_review=True).select_related('property')[:10]
        ]
    rows = []
    for a in assignments_qs:
        sessions = today_sessions.get(a.property_id, [])
        # "Current" record for can-clock-in/out purposes: the open session
        # if one exists (even from a night shift still on yesterday's
        # date), else today's most recent (closed) session, else none.
        current_record = open_records.get(a.property_id) or (sessions[-1] if sessions else None)
        today_hours = round(sum(s.hours_worked() or 0 for s in sessions), 1)
        rows.append({
            'assignment': a,
            'record': current_record,
            'sessions': sessions,
            'today_hours': today_hours,
            # A session left open past REMINDER_INTERVAL_HOURS is almost
            # always a forgotten clock-out — flagged so the page can nudge
            # "are you still there?" instead of letting it run forever
            # unnoticed. is_flagged is the stronger FLAG_AFTER_HOURS state.
            'is_stale': bool(a.property_id in open_records and current_record.is_stale_open()),
            'is_flagged': bool(a.property_id in open_records and current_record.is_flagged_open()),
        })
    return {
        'rows': rows,
        'unconfirmed': unconfirmed,
        'today': today,
        'week_hours': week_hours,
        'month_hours': month_hours,
        'recent_leaves': recent_leaves,
        'leave_taken_this_year': leave_taken_this_year,
    }


def _scanned_step(request, rows):
    """What the code read with the phone's own camera (see scan) leads to:
    start work, end it, or nothing more today."""
    code = request.GET.get('scan', '')
    for row in rows:
        assignment, record = row['assignment'], row['record']
        if not was_scanned(assignment.property, code):
            continue
        single = assignment.attendance_mode == StaffPropertyAssignment.AttendanceMode.SINGLE_CHECKIN
        if single:
            action, url = (None, '') if record else ('clock-in', 'attendance:clock_in')
        elif record and not record.clock_out_at:
            action, url = 'clock-out', 'attendance:clock_out'
        else:
            action, url = 'clock-in', 'attendance:clock_in'
        return {'property': assignment.property, 'code': code, 'action': action,
                'url': reverse(url, args=[assignment.property_id]) if url else ''}
    return None


@login_required
def my_attendance(request):
    context = attendance_summary(request)
    context['scanned'] = _scanned_step(request, context['rows'])
    context['asked'] = 'check' in request.GET
    return render(request, 'attendance/my_attendance.html', context)


@login_required
def payroll(request):
    """Verified work summary, this month's daily timesheet, and payout
    history for the logged-in staff member. There's no salary/rate model
    (see core/staff_dashboard.py) — StaffPayout only records that a payout
    happened, so admins have a trail and this page has something real to
    show instead of "not configured yet"."""
    profile = getattr(request.user, 'staff_profile', None)
    today = timezone.localdate()
    month_start = today.replace(day=1)
    summary = attendance_summary(request, leave_limit=1)
    if profile is None:
        month_records = AttendanceRecord.objects.none()
        days_present = 0
        recent_payouts = StaffPayout.objects.none()
    else:
        month_records = AttendanceRecord.objects.filter(
            staff=profile, date__gte=month_start
        ).select_related('property').order_by('-date')
        # Multiple sessions can share a date now, so count distinct days
        # worked rather than rows.
        days_present = month_records.filter(clock_in_at__isnull=False).values('date').distinct().count()
        recent_payouts = StaffPayout.objects.filter(staff=profile).order_by('-paid_on')[:12]
    return render(request, 'attendance/payroll.html', {
        'today': today,
        'month_label': today.strftime('%B %Y'),
        'week_hours': summary['week_hours'],
        'month_hours': summary['month_hours'],
        'leave_taken_this_year': summary['leave_taken_this_year'],
        'days_present': days_present,
        'month_records': month_records,
        'recent_payouts': recent_payouts,
    })


@login_required
def request_leave(request):
    profile = getattr(request.user, 'staff_profile', None)
    form = LeaveRequestForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        if profile is None:
            messages.error(request, 'No staff profile linked to your account.')
            return redirect('attendance:my_attendance')
        leave = form.save(commit=False)
        leave.staff = profile
        leave.save()
        log_action(request, 'attendance.leave_requested', obj=leave, property=profile.property)
        messages.success(request, 'Leave request submitted.')
        return redirect('attendance:my_attendance')
    return render(request, 'attendance/leave_request_form.html', {'form': form})


def _filtered_leaves(request):
    leaves = scope_queryset(request, LeaveRequest.objects.select_related('staff__user', 'staff__property'), field='staff__property')
    status_filter = request.GET.get('status', LeaveRequest.Status.PENDING)
    if status_filter:
        leaves = leaves.filter(status=status_filter)
    return leaves, status_filter


@role_required(*ATTENDANCE_MANAGE_ROLES)
def leave_requests(request):
    leaves, status_filter = _filtered_leaves(request)
    return render(request, 'attendance/leave_requests.html', {
        'leaves': paginate(request, leaves, per_page=30),
        'status_filter': status_filter,
        'status_choices': LeaveRequest.Status.choices,
        'decision_form': LeaveDecisionForm(),
    })


@role_required(*ATTENDANCE_MANAGE_ROLES)
def leave_requests_export(request):
    from reports.excel import render_workbook_xlsx

    leaves, status_filter = _filtered_leaves(request)
    subtitle = f'Status: {dict(LeaveRequest.Status.choices).get(status_filter, "All")}' if status_filter else 'All statuses'
    rows = [
        [
            leave.staff.user.username,
            leave.get_leave_type_display(),
            leave.start_date.strftime('%Y-%m-%d'),
            leave.end_date.strftime('%Y-%m-%d'),
            leave.days,
            leave.reason,
            leave.get_status_display(),
            leave.decided_by.get_username() if leave.decided_by else '',
            timezone.localtime(leave.decided_at).strftime('%Y-%m-%d %H:%M') if leave.decided_at else '',
            leave.decision_note,
        ]
        for leave in leaves.order_by('-start_date')[:5000]
    ]
    return render_workbook_xlsx(
        'leave-requests.xlsx',
        [{
            'name': 'Leave Requests',
            'subtitle': subtitle,
            'headers': ['Staff', 'Type', 'Start', 'End', 'Days', 'Reason', 'Status', 'Decided By', 'Decided At', 'Note'],
            'rows': rows,
        }],
        workbook_title='Leave Requests',
    )


@role_required(*ATTENDANCE_MANAGE_ROLES)
@require_POST
def leave_decide(request, pk, decision):
    leave = get_object_or_404(scope_queryset(request, LeaveRequest.objects.select_related('staff'), field='staff__property'), pk=pk)
    if leave.status != LeaveRequest.Status.PENDING:
        messages.error(request, 'This leave request was already decided.')
        return redirect('attendance:leave_requests')
    form = LeaveDecisionForm(request.POST)
    note = form.data.get('decision_note', '') if form.is_valid() else ''
    if decision == 'approve':
        leave.approve(request.user, note=note)
        messages.success(request, f'Leave approved for {leave.staff.user.username}.')
    elif decision == 'reject':
        leave.reject(request.user, note=note)
        messages.success(request, f'Leave rejected for {leave.staff.user.username}.')
    else:
        messages.error(request, 'Unknown decision.')
        return redirect('attendance:leave_requests')
    log_action(request, f'attendance.leave_{decision}d', obj=leave, property=leave.staff.property, metadata={'note': note})
    return redirect('attendance:leave_requests')


@role_required(*ATTENDANCE_MANAGE_ROLES)
def payouts(request):
    payouts_qs = scope_queryset(request, StaffPayout.objects.select_related('staff__user', 'property'))
    return render(request, 'attendance/payout_list.html', {
        'payouts': paginate(request, payouts_qs, per_page=30),
        'form': StaffPayoutForm(staff_queryset=_staff_queryset(request)),
    })


@role_required(*ATTENDANCE_MANAGE_ROLES)
def add_payout(request):
    form = StaffPayoutForm(request.POST or None, staff_queryset=_staff_queryset(request))
    if request.method == 'POST' and form.is_valid():
        payout = form.save(commit=False)
        payout.property = payout.staff.property
        payout.created_by = request.user
        payout.save()
        log_action(request, 'attendance.payout_recorded', obj=payout, property=payout.property,
                   metadata={'amount': str(payout.amount)})
        messages.success(request, f'Payout of {payout.amount} recorded for {payout.staff.user.username}.')
        return redirect('attendance:payouts')
    payouts_qs = scope_queryset(request, StaffPayout.objects.select_related('staff__user', 'property'))
    return render(request, 'attendance/payout_list.html', {
        'payouts': paginate(request, payouts_qs, per_page=30),
        'form': form,
    })


@role_required(*ATTENDANCE_MANAGE_ROLES)
@require_POST
def delete_payout(request, pk):
    payout = get_object_or_404(scope_queryset(request, StaffPayout.objects.select_related('staff__user')), pk=pk)
    log_action(request, 'attendance.payout_deleted', obj=payout, property=payout.property,
               metadata={'amount': str(payout.amount)})
    payout.delete()
    messages.success(request, 'Payout entry deleted.')
    return redirect('attendance:payouts')


@role_required(*ATTENDANCE_MANAGE_ROLES)
def payouts_export(request):
    from reports.excel import render_workbook_xlsx

    payouts_qs = scope_queryset(request, StaffPayout.objects.select_related('staff__user', 'property'))
    rows = [
        [
            p.staff.user.username,
            p.property.name,
            p.period_start.strftime('%Y-%m-%d'),
            p.period_end.strftime('%Y-%m-%d'),
            float(p.amount),
            p.paid_on.strftime('%Y-%m-%d'),
            p.note,
            p.created_by.get_username() if p.created_by else '',
        ]
        for p in payouts_qs.order_by('-paid_on')[:5000]
    ]
    total = sum((p.amount for p in payouts_qs), start=0)
    return render_workbook_xlsx(
        'staff-payouts.xlsx',
        [{
            'name': 'Payouts',
            'headers': ['Staff', 'Property', 'Period Start', 'Period End', 'Amount', 'Paid On', 'Note', 'Recorded By'],
            'rows': rows,
            'totals_row': ['', '', '', 'Total', float(total), '', '', ''],
        }],
        workbook_title='Staff Payouts',
    )


def _resolve_assignment(request, property_pk):
    profile = getattr(request.user, 'staff_profile', None)
    if profile is None:
        return None
    return StaffPropertyAssignment.objects.select_related('property', 'staff').filter(
        staff=profile, property_id=property_pk, is_active=True
    ).first()


def _finite_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _read_coordinates(request):
    latitude = _finite_float(request.POST.get('latitude'))
    longitude = _finite_float(request.POST.get('longitude'))
    if latitude is None or longitude is None or abs(latitude) > 90 or abs(longitude) > 180:
        return None, None
    return latitude, longitude


def _read_local_datetime(request, name):
    """Parse a ``datetime-local`` input, which carries local time with no zone."""
    try:
        value = datetime.datetime.fromisoformat(request.POST.get(name, ''))
    except ValueError:
        return None
    return timezone.make_aware(value) if timezone.is_naive(value) else value


def _local_input(value):
    return timezone.localtime(value).strftime('%Y-%m-%dT%H:%M')


def _scan_needed():
    return JsonResponse({
        'ok': False, 'needs_scan': True, 'error': 'Scan the staff QR code at reception.',
    }, status=400)


@login_required
@require_POST
def clock_in(request, property_pk):
    assignment = _resolve_assignment(request, property_pk)
    if assignment is None:
        return JsonResponse({'ok': False, 'error': 'No active assignment for this property.'}, status=400)
    property_obj = assignment.property
    if scan_missing(property_obj, request.POST.get('qr')):
        return _scan_needed()
    if property_obj.latitude is None or property_obj.longitude is None:
        return JsonResponse({'ok': False, 'error': 'This property has no location configured yet.'}, status=400)
    latitude, longitude = _read_coordinates(request)
    if latitude is None:
        return JsonResponse({'ok': False, 'error': 'Location data missing or invalid.'}, status=400)

    distance = distance_to(property_obj, latitude, longitude)
    if distance > property_obj.checkin_radius_meters:
        return JsonResponse(
            {'ok': False, 'error': f'You are {distance}m away — must be within {property_obj.checkin_radius_meters}m to clock in.'},
            status=400,
        )

    # An open shift from any date blocks a fresh clock-in (night shifts cross
    # midnight). Single daily check-ins are never "open", so they only block
    # a second one on the same day.
    if assignment.attendance_mode == StaffPropertyAssignment.AttendanceMode.SINGLE_CHECKIN:
        if AttendanceRecord.objects.filter(
            staff=assignment.staff, property=property_obj, date=timezone.localdate(), clock_in_at__isnull=False,
        ).exists():
            return JsonResponse({'ok': False, 'error': 'You have already checked in today.'}, status=400)
    open_record = open_shift(assignment.staff, property_obj)
    if open_record:
        return JsonResponse({
            'ok': False,
            'error': f'Already clocked in since {timezone.localtime(open_record.clock_in_at):%d %b, %I:%M %p} — clock out first.',
        }, status=400)

    # No daily uniqueness constraint anymore — a staff member may clock in
    # more than once per day (e.g. leaves and comes back for a second
    # shift). The open_record check above is what actually prevents a
    # second concurrent clock-in; this always starts a fresh session.
    today = timezone.localdate()
    now = timezone.now()
    record = AttendanceRecord.objects.create(
        staff=assignment.staff, property=property_obj, date=today,
        clock_in_at=now, last_inside_at=now, clock_in_latitude=latitude,
        clock_in_longitude=longitude, clock_in_distance_m=distance,
    )
    log_action(
        request, 'attendance.clocked_in', obj=record, property=property_obj,
        metadata={'latitude': latitude, 'longitude': longitude, 'distance_m': distance,
                  'scanned': was_scanned(property_obj, request.POST.get('qr'))},
    )
    return JsonResponse({'ok': True, 'clock_in_at': record.clock_in_at.isoformat(), 'distance_m': distance})


@login_required
@require_POST
def clock_out(request, property_pk):
    assignment = _resolve_assignment(request, property_pk)
    if assignment is None:
        return JsonResponse({'ok': False, 'error': 'No active assignment for this property.'}, status=400)
    if assignment.attendance_mode == StaffPropertyAssignment.AttendanceMode.SINGLE_CHECKIN:
        return JsonResponse({'ok': False, 'error': 'This assignment only requires a single daily check-in.'}, status=400)
    property_obj = assignment.property
    record = open_shift(assignment.staff, property_obj)
    if record is None:
        return JsonResponse({'ok': False, 'error': 'Clock in before clocking out.'}, status=400)

    # Ending work always succeeds. Away from the property (or with no usable
    # location) we ask when they left and a manager confirms it.
    latitude, longitude = _read_coordinates(request)
    distance = None
    if latitude is not None and property_obj.latitude is not None and property_obj.longitude is not None:
        distance = distance_to(property_obj, latitude, longitude)
    try:
        if distance is not None and distance <= property_obj.checkin_radius_meters:
            if scan_missing(property_obj, request.POST.get('qr')):
                return _scan_needed()
            record = end_at_property(record, latitude, longitude, distance, request)
        else:
            left_at = _read_local_datetime(request, 'left_at')
            if left_at is None:
                earliest, latest = leave_time_range(record)
                return JsonResponse({
                    'ok': False, 'needs_left_at': True,
                    'min': _local_input(earliest), 'max': _local_input(latest),
                    'error': 'You are not at the property. Tell us when you left.',
                }, status=409)
            record = end_away(record, left_at, request, distance=distance)
    except ValidationError as exc:
        return JsonResponse({'ok': False, 'error': exc.messages[0]}, status=400)
    return JsonResponse({
        'ok': True, 'clock_out_at': record.clock_out_at.isoformat(),
        'distance_m': distance, 'needs_review': record.needs_review,
    })


@login_required
@require_POST
def ping(request, property_pk):
    """Location check sent by core/js/attendance-ping.js while a shift is open."""
    assignment = _resolve_assignment(request, property_pk)
    record = open_shift(assignment.staff, assignment.property) if assignment else None
    if record is None:
        return JsonResponse({'ok': True, 'state': 'no_shift'})
    latitude, longitude = _read_coordinates(request)
    if latitude is None:
        return JsonResponse({'ok': False, 'error': 'Location data missing or invalid.'}, status=400)
    accuracy = _finite_float(request.POST.get('accuracy'))
    if accuracy is not None and accuracy < 0:
        accuracy = None
    return JsonResponse({'ok': True, 'state': record_ping(record, latitude, longitude, accuracy, request)})


@login_required
@require_POST
def report_left(request, pk):
    record = get_object_or_404(AttendanceRecord, pk=pk, staff__user=request.user)
    left_at = _read_local_datetime(request, 'left_at')
    if left_at is None:
        messages.error(request, 'Enter the time you left.')
        return redirect('attendance:my_attendance')
    try:
        report_leave_time(record, left_at, request)
        messages.success(request, 'Thank you. Your manager will confirm the time.')
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    return redirect('attendance:my_attendance')


@login_required
def scan(request, code):
    """Where the QR code leads when it is read with the phone's own camera.
    Nothing is saved here: the attendance page asks first."""
    property_obj = Property.objects.filter(attendance_qr_token=code).first()
    if property_obj is None:
        messages.error(request, 'This QR code is no longer used. Scan the one at reception.')
    elif _resolve_assignment(request, property_obj.pk) is None:
        messages.error(request, f'You are not assigned to {property_obj.name}. Ask your manager.')
    else:
        return redirect(f"{reverse('attendance:my_attendance')}?{urlencode({'scan': code})}")
    return redirect('attendance:my_attendance')


CHECK_CHOICES = ((0, 'Never'), (30, 'Every 30 minutes'), (60, 'Every hour'), (120, 'Every 2 hours'),
                 (180, 'Every 3 hours'), (240, 'Every 4 hours'))


@role_required(*ATTENDANCE_MANAGE_ROLES, Role.RECEPTIONIST, require_property=True)
def staff_qr(request):
    """The code for the reception screen; managers also decide the rules here."""
    property_obj = request.active_property
    profile = getattr(request.user, 'staff_profile', None)
    can_manage = is_admin_role(request.user) or (profile is not None and profile.role in ATTENDANCE_MANAGE_ROLES)
    if request.method == 'POST':
        if not can_manage:
            return render(request, '403.html', status=403)
        if request.POST.get('action') == 'new_code':
            new_code(property_obj)
            log_action(request, 'attendance.staff_qr_created', obj=property_obj, property=property_obj)
            messages.success(request, 'The new QR code is ready. Staff now scan it to start and end work.')
        else:
            minutes = request.POST.get('presence_check_minutes', '')
            if minutes in {str(value) for value, _ in CHECK_CHOICES}:
                property_obj.presence_check_minutes = int(minutes)
            property_obj.attendance_qr_required = bool(
                property_obj.attendance_qr_token and request.POST.get('attendance_qr_required'))
            property_obj.save(update_fields=['presence_check_minutes', 'attendance_qr_required'])
            log_action(request, 'attendance.settings_changed', obj=property_obj, property=property_obj, metadata={
                'scan_required': property_obj.attendance_qr_required, 'check_minutes': property_obj.presence_check_minutes})
            messages.success(request, 'Saved.')
        return redirect('attendance:staff_qr')
    return render(request, 'attendance/staff_qr.html', {
        'property': property_obj,
        'picture': picture(request, property_obj) if property_obj.attendance_qr_token else '',
        'can_manage': can_manage,
        'check_choices': CHECK_CHOICES,
        'has_location': property_obj.latitude is not None and property_obj.longitude is not None,
    })


@role_required(*ATTENDANCE_MANAGE_ROLES)
def who_is_here(request):
    throttled_close_unconfirmed_shifts()
    rows = board(scope_queryset(request, StaffPropertyAssignment.objects.all()))
    working = [row for row in rows if row['record']]
    return render(request, 'attendance/who_is_here.html', {
        'rows': rows,
        'here': sum(row['state'] == 'here' for row in rows),
        'working': len(working),
        'not_sure': sum(row['state'] not in ('here', 'waiting') for row in working),
        'can_ask': any(row['reachable'] for row in working),
        'several_properties': len({row['property'].pk for row in rows}) > 1,
        'now': timezone.now(),
    })


@role_required(*ATTENDANCE_MANAGE_ROLES)
@require_POST
def ask_now(request):
    """Ask one person, or everybody who is working."""
    shifts = scope_queryset(request, AttendanceRecord.objects.open_shifts().select_related('staff__user', 'property'))
    one = request.POST.get('record', '')
    shifts = shifts.filter(pk=one) if one.isdecimal() else shifts
    asked = unreachable = waiting = 0
    for record in shifts:
        if shift_state(record) == 'waiting':
            waiting += 1
        elif ask_if_here(record):
            asked += 1
            log_action(request, 'attendance.asked_if_here', obj=record, property=record.property)
        else:
            unreachable += 1
    if asked:
        messages.success(request, f'Asked {asked} {"person" if asked == 1 else "people"}. They have 10 minutes to answer.')
    if waiting and not asked:
        messages.info(request, 'Already asked. Wait for the answer first.')
    if unreachable:
        messages.warning(request, f'{unreachable} could not be asked: they have to press "Turn on notifications" on their phone.')
    if not (asked or waiting or unreachable):
        messages.info(request, 'Nobody is working right now.')
    return redirect('attendance:who_is_here')


@role_required(*ATTENDANCE_MANAGE_ROLES)
def review(request):
    throttled_close_unconfirmed_shifts()
    pending = scope_queryset(
        request, AttendanceRecord.objects.filter(needs_review=True).select_related('staff__user', 'property'),
    ).order_by('clock_in_at')
    page = paginate(request, pending, per_page=30)
    for record in page:
        record.is_own = _is_own_record(request, record)
    return render(request, 'attendance/review.html', {'records': page})


@role_required(*ATTENDANCE_MANAGE_ROLES)
@require_POST
def confirm_review(request, pk):
    record = get_object_or_404(
        scope_queryset(request, AttendanceRecord.objects.select_related('staff__user', 'property')), pk=pk)
    clock_out_at = _read_local_datetime(request, 'clock_out_at')
    if _is_own_record(request, record):
        messages.error(request, 'Another manager or an admin must confirm your own shift.')
    elif clock_out_at is None:
        messages.error(request, 'Enter a valid end time.')
    else:
        try:
            record = review_shift(record, clock_out_at, request.user, request)
            messages.success(request, f'{record.staff.user.username} — shift confirmed at {record.hours_worked():.1f} hours.')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    return redirect('attendance:review')


@login_required
@require_POST
def save_push_subscription(request):
    """Save a browser's Web Push subscription so send_attendance_reminders
    can push "are you still there?" nudges to it. Called by
    core/static/core/js/push-notifications.js after the staff member grants
    notification permission."""
    profile = getattr(request.user, 'staff_profile', None)
    if profile is None:
        return JsonResponse({'ok': False, 'error': 'No staff profile linked to your account.'}, status=400)
    try:
        payload = json.loads(request.body)
        endpoint = payload['endpoint']
        keys = payload['keys']
        p256dh = keys['p256dh']
        auth = keys['auth']
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({'ok': False, 'error': 'Invalid subscription payload.'}, status=400)
    PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            'staff': profile,
            'p256dh': p256dh,
            'auth': auth,
            'user_agent': request.META.get('HTTP_USER_AGENT', '')[:255],
        },
    )
    return JsonResponse({'ok': True})
