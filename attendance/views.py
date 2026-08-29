from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import StaffProfile
from accounts.permissions import Role, is_global_admin, role_required, scope_queryset
from audit.utils import log_action
from core.pagination import paginate
from properties.models import Property

from .forms import LeaveDecisionForm, LeaveRequestForm, StaffPropertyAssignmentForm
from .geo import haversine_distance_meters
from .models import AttendanceRecord, LeaveRequest, StaffPropertyAssignment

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
def records(request):
    records_qs = scope_queryset(request, AttendanceRecord.objects.select_related('staff__user', 'property'))
    date_filter = request.GET.get('date')
    if date_filter:
        records_qs = records_qs.filter(date=date_filter)
    return render(request, 'attendance/record_list.html', {'records': records_qs[:200], 'date_filter': date_filter or ''})


def attendance_summary(request, leave_limit=10):
    """Today's clock-in/out status, hours worked, and leave summary for the
    logged-in staff member — shared by `my_attendance` and any other page
    that embeds the same widget (e.g. the staff dashboard)."""
    profile = getattr(request.user, 'staff_profile', None)
    today = timezone.localdate()
    week_start = today - timezone.timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    if profile is None:
        assignments_qs = StaffPropertyAssignment.objects.none()
        today_records = {}
        week_hours = month_hours = 0
        recent_leaves = LeaveRequest.objects.none()
        leave_taken_this_year = 0
    else:
        assignments_qs = StaffPropertyAssignment.objects.select_related('property').filter(staff=profile, is_active=True)
        today_records = {r.property_id: r for r in AttendanceRecord.objects.filter(staff=profile, date=today)}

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
    rows = [{'assignment': a, 'record': today_records.get(a.property_id)} for a in assignments_qs]
    return {
        'rows': rows,
        'today': today,
        'week_hours': week_hours,
        'month_hours': month_hours,
        'recent_leaves': recent_leaves,
        'leave_taken_this_year': leave_taken_this_year,
    }


@login_required
def my_attendance(request):
    return render(request, 'attendance/my_attendance.html', attendance_summary(request))


@login_required
def payroll(request):
    """Verified work summary + this month's daily timesheet for the logged-in
    staff member. There's no salary/payout model yet (see
    core/staff_dashboard.py), so this shows hours and attendance, not money."""
    profile = getattr(request.user, 'staff_profile', None)
    today = timezone.localdate()
    month_start = today.replace(day=1)
    summary = attendance_summary(request, leave_limit=1)
    if profile is None:
        month_records = AttendanceRecord.objects.none()
        days_present = 0
    else:
        month_records = AttendanceRecord.objects.filter(
            staff=profile, date__gte=month_start
        ).select_related('property').order_by('-date')
        days_present = month_records.filter(clock_in_at__isnull=False).count()
    return render(request, 'attendance/payroll.html', {
        'today': today,
        'month_label': today.strftime('%B %Y'),
        'week_hours': summary['week_hours'],
        'month_hours': summary['month_hours'],
        'leave_taken_this_year': summary['leave_taken_this_year'],
        'days_present': days_present,
        'month_records': month_records,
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


@role_required(*ATTENDANCE_MANAGE_ROLES)
def leave_requests(request):
    leaves = scope_queryset(request, LeaveRequest.objects.select_related('staff__user', 'staff__property'), field='staff__property')
    status_filter = request.GET.get('status', LeaveRequest.Status.PENDING)
    if status_filter:
        leaves = leaves.filter(status=status_filter)
    return render(request, 'attendance/leave_requests.html', {
        'leaves': paginate(request, leaves, per_page=30),
        'status_filter': status_filter,
        'status_choices': LeaveRequest.Status.choices,
        'decision_form': LeaveDecisionForm(),
    })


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


def _resolve_assignment(request, property_pk):
    profile = getattr(request.user, 'staff_profile', None)
    if profile is None:
        return None
    return StaffPropertyAssignment.objects.select_related('property', 'staff').filter(
        staff=profile, property_id=property_pk, is_active=True
    ).first()


def _read_coordinates(request):
    try:
        return float(request.POST.get('latitude')), float(request.POST.get('longitude'))
    except (TypeError, ValueError):
        return None, None


@login_required
@require_POST
def clock_in(request, property_pk):
    assignment = _resolve_assignment(request, property_pk)
    if assignment is None:
        return JsonResponse({'ok': False, 'error': 'No active assignment for this property.'}, status=400)
    property_obj = assignment.property
    if property_obj.latitude is None or property_obj.longitude is None:
        return JsonResponse({'ok': False, 'error': 'This property has no location configured yet.'}, status=400)
    latitude, longitude = _read_coordinates(request)
    if latitude is None:
        return JsonResponse({'ok': False, 'error': 'Location data missing or invalid.'}, status=400)

    distance = round(haversine_distance_meters(latitude, longitude, property_obj.latitude, property_obj.longitude))
    if distance > property_obj.checkin_radius_meters:
        return JsonResponse(
            {'ok': False, 'error': f'You are {distance}m away — must be within {property_obj.checkin_radius_meters}m to clock in.'},
            status=400,
        )

    today = timezone.localdate()
    record, _created = AttendanceRecord.objects.get_or_create(staff=assignment.staff, property=property_obj, date=today)
    if record.clock_in_at:
        return JsonResponse({'ok': False, 'error': 'Already clocked in today.'}, status=400)
    record.clock_in_at = timezone.now()
    record.clock_in_latitude = latitude
    record.clock_in_longitude = longitude
    record.clock_in_distance_m = distance
    record.save(update_fields=['clock_in_at', 'clock_in_latitude', 'clock_in_longitude', 'clock_in_distance_m'])
    log_action(
        request, 'attendance.clocked_in', obj=record, property=property_obj,
        metadata={'latitude': latitude, 'longitude': longitude, 'distance_m': distance},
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
    if property_obj.latitude is None or property_obj.longitude is None:
        return JsonResponse({'ok': False, 'error': 'This property has no location configured yet.'}, status=400)
    latitude, longitude = _read_coordinates(request)
    if latitude is None:
        return JsonResponse({'ok': False, 'error': 'Location data missing or invalid.'}, status=400)

    distance = round(haversine_distance_meters(latitude, longitude, property_obj.latitude, property_obj.longitude))
    if distance > property_obj.checkin_radius_meters:
        return JsonResponse(
            {'ok': False, 'error': f'You are {distance}m away — must be within {property_obj.checkin_radius_meters}m to clock out.'},
            status=400,
        )

    today = timezone.localdate()
    try:
        record = AttendanceRecord.objects.get(staff=assignment.staff, property=property_obj, date=today)
    except AttendanceRecord.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Clock in before clocking out.'}, status=400)
    if not record.clock_in_at:
        return JsonResponse({'ok': False, 'error': 'Clock in before clocking out.'}, status=400)
    if record.clock_out_at:
        return JsonResponse({'ok': False, 'error': 'Already clocked out today.'}, status=400)
    record.clock_out_at = timezone.now()
    record.clock_out_latitude = latitude
    record.clock_out_longitude = longitude
    record.clock_out_distance_m = distance
    record.save(update_fields=['clock_out_at', 'clock_out_latitude', 'clock_out_longitude', 'clock_out_distance_m'])
    log_action(
        request, 'attendance.clocked_out', obj=record, property=property_obj,
        metadata={'latitude': latitude, 'longitude': longitude, 'distance_m': distance},
    )
    return JsonResponse({'ok': True, 'clock_out_at': record.clock_out_at.isoformat(), 'distance_m': distance})
