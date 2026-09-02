from django.conf import settings
from django.db import models
from django.utils import timezone


class StaffPropertyAssignment(models.Model):
    class AttendanceMode(models.TextChoices):
        SINGLE_CHECKIN = 'single', 'Single daily check-in'
        CLOCK_IN_OUT = 'clock_in_out', 'Clock in / clock out'

    staff = models.ForeignKey('accounts.StaffProfile', on_delete=models.CASCADE, related_name='property_assignments')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='staff_assignments')
    attendance_mode = models.CharField(max_length=16, choices=AttendanceMode.choices, default=AttendanceMode.CLOCK_IN_OUT)
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('staff', 'property')
        ordering = ['staff__user__username', 'property__name']

    def __str__(self):
        return f'{self.staff} @ {self.property} ({self.get_attendance_mode_display()})'


class AttendanceRecord(models.Model):
    # A session open longer than this without a clock-out is almost always
    # a forgotten clock-out, not a real shift — used to prompt "are you
    # still there?" reminders rather than silently letting it run forever.
    STALE_OPEN_HOURS = 12

    staff = models.ForeignKey('accounts.StaffProfile', on_delete=models.CASCADE, related_name='attendance_records')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='attendance_records')
    date = models.DateField()
    clock_in_at = models.DateTimeField(null=True, blank=True)
    clock_in_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    clock_in_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    clock_in_distance_m = models.PositiveIntegerField(null=True, blank=True)
    clock_out_at = models.DateTimeField(null=True, blank=True)
    clock_out_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    clock_out_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    clock_out_distance_m = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # No longer unique per (staff, property, date) — a staff member can
        # clock in/out more than once in the same day (e.g. leaves mid-shift
        # and returns later). Overlapping open sessions for the same
        # staff+property are prevented in the clock_in view instead.
        indexes = [models.Index(fields=['staff', 'property', 'date'])]
        ordering = ['-date', 'clock_in_at']

    def __str__(self):
        return f'{self.staff} @ {self.property} on {self.date}'

    def is_stale_open(self):
        if not self.clock_in_at or self.clock_out_at:
            return False
        return (timezone.now() - self.clock_in_at).total_seconds() / 3600 >= self.STALE_OPEN_HOURS

    def hours_worked(self):
        if self.clock_in_at and self.clock_out_at:
            return (self.clock_out_at - self.clock_in_at).total_seconds() / 3600
        return None


class LeaveRequest(models.Model):
    class LeaveType(models.TextChoices):
        CASUAL = 'casual', 'Casual'
        SICK = 'sick', 'Sick'
        PAID = 'paid', 'Paid'
        UNPAID = 'unpaid', 'Unpaid'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'

    staff = models.ForeignKey('accounts.StaffProfile', on_delete=models.CASCADE, related_name='leave_requests')
    leave_type = models.CharField(max_length=16, choices=LeaveType.choices, default=LeaveType.CASUAL)
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(max_length=280, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=280, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date']

    @property
    def days(self):
        return (self.end_date - self.start_date).days + 1

    @property
    def status_css_class(self):
        return {
            self.Status.APPROVED: 'good-status',
            self.Status.REJECTED: 'danger-status',
            self.Status.PENDING: 'warn',
        }.get(self.status, '')

    def approve(self, user, note=''):
        self.status = self.Status.APPROVED
        self.decided_by = user
        self.decided_at = timezone.now()
        self.decision_note = note
        self.save(update_fields=['status', 'decided_by', 'decided_at', 'decision_note'])

    def reject(self, user, note=''):
        self.status = self.Status.REJECTED
        self.decided_by = user
        self.decided_at = timezone.now()
        self.decision_note = note
        self.save(update_fields=['status', 'decided_by', 'decided_at', 'decision_note'])

    def __str__(self):
        return f'{self.staff} leave {self.start_date} to {self.end_date}'


class StaffPayout(models.Model):
    """A recorded salary/wage disbursement to a staff member.

    There's no rate/salary model in this codebase (see
    core/staff_dashboard.py's ``_payroll`` docstring) — this only records
    that a payout *happened*, for a period, so admins have a paper trail
    and the staff payroll screen has something real to show instead of
    "not configured yet".
    """
    staff = models.ForeignKey('accounts.StaffProfile', on_delete=models.CASCADE, related_name='payouts')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='staff_payouts')
    period_start = models.DateField()
    period_end = models.DateField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    paid_on = models.DateField(default=timezone.localdate)
    note = models.CharField(max_length=280, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-paid_on', '-created_at']

    def __str__(self):
        return f'{self.staff} — {self.amount} on {self.paid_on}'
