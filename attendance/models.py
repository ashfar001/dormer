from django.conf import settings
from django.db import models
from django.utils import timezone

# AttendanceRecord has a field called `property`, which hides the builtin.
property_decorator = property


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


class AttendanceRecordQuerySet(models.QuerySet):
    def open_shifts(self):
        """Shifts still running. "Single daily check-in" records never get a
        clock-out, so they are finished the moment they are made."""
        single = StaffPropertyAssignment.objects.filter(
            staff=models.OuterRef('staff'), property=models.OuterRef('property'),
            attendance_mode=StaffPropertyAssignment.AttendanceMode.SINGLE_CHECKIN,
        )
        return self.filter(clock_in_at__isnull=False, clock_out_at__isnull=True).exclude(models.Exists(single))


class AttendanceRecord(models.Model):
    # A session left open this long gets a push/in-page "are you still
    # there?" nudge, repeated at the same interval until it's closed.
    REMINDER_INTERVAL_HOURS = 4
    # Past this long open, it's flagged for manager review — almost always
    # a forgotten clock-out at this point, not a real shift.
    FLAG_AFTER_HOURS = 8

    class EndMethod(models.TextChoices):
        NORMAL = 'normal', 'Ended at the property'
        AWAY = 'away', 'Ended away from the property'
        AUTO_LEFT = 'auto_left', 'Ended automatically — left the property'
        AUTO_TIMEOUT = 'auto_timeout', 'Ended automatically — no location check'
        MANAGER = 'manager', 'Ended by a manager'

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
    # Set by send_attendance_reminders each time a reminder push goes out,
    # so the next run knows whether another REMINDER_INTERVAL_HOURS has
    # passed since the last one.
    last_reminder_at = models.DateTimeField(null=True, blank=True)
    # Set once, the first time the open session crosses FLAG_AFTER_HOURS —
    # surfaced to managers on the Records page.
    flagged_at = models.DateTimeField(null=True, blank=True)
    # db_default keeps an older version of the site able to add shifts.
    # Latest location-check state only — no location trail is kept.
    last_inside_at = models.DateTimeField(null=True, blank=True)
    last_ping_at = models.DateTimeField(null=True, blank=True)
    outside_since = models.DateTimeField(null=True, blank=True)
    end_method = models.CharField(max_length=16, choices=EndMethod.choices, blank=True, default='', db_default='')
    # The leaving time the staff member gave, when the system couldn't be sure.
    reported_out_at = models.DateTimeField(null=True, blank=True)
    needs_review = models.BooleanField(default=False, db_default=False)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    reviewed_at = models.DateTimeField(null=True, blank=True)

    objects = AttendanceRecordQuerySet.as_manager()

    class Meta:
        # No longer unique per (staff, property, date) — a staff member can
        # clock in/out more than once in the same day (e.g. leaves mid-shift
        # and returns later). Overlapping open sessions for the same
        # staff+property are prevented in the clock_in view instead.
        indexes = [models.Index(fields=['staff', 'property', 'date'])]
        ordering = ['-date', 'clock_in_at']

    def __str__(self):
        return f'{self.staff} @ {self.property} on {self.date}'

    @property_decorator
    def last_confirmed_at(self):
        """The last moment we know they were at the property."""
        return self.last_inside_at or self.clock_in_at

    @property_decorator
    def awaiting_leave_time(self):
        """Ended automatically, and the staff member hasn't said when they left."""
        return bool(self.needs_review and self.reported_out_at is None and self.end_method in (
            self.EndMethod.AUTO_LEFT, self.EndMethod.AUTO_TIMEOUT))

    def hours_open(self):
        """Hours since clock-in for a still-open session, else None."""
        if not self.clock_in_at or self.clock_out_at:
            return None
        return (timezone.now() - self.clock_in_at).total_seconds() / 3600

    def is_stale_open(self):
        hours = self.hours_open()
        return hours is not None and hours >= self.REMINDER_INTERVAL_HOURS

    def is_flagged_open(self):
        hours = self.hours_open()
        return hours is not None and hours >= self.FLAG_AFTER_HOURS

    def due_for_reminder(self):
        """True once REMINDER_INTERVAL_HOURS have passed since clock-in,
        and again every REMINDER_INTERVAL_HOURS after the last reminder."""
        hours = self.hours_open()
        if hours is None or hours < self.REMINDER_INTERVAL_HOURS:
            return False
        if self.last_reminder_at is None:
            return True
        hours_since_last = (timezone.now() - self.last_reminder_at).total_seconds() / 3600
        return hours_since_last >= self.REMINDER_INTERVAL_HOURS

    def hours_worked(self):
        if self.clock_in_at and self.clock_out_at:
            return (self.clock_out_at - self.clock_in_at).total_seconds() / 3600
        return None


class PushSubscription(models.Model):
    """A device's Web Push subscription (browser/OS notification endpoint),
    saved when a staff member grants notification permission on the
    dashboard or My Attendance page. Consumed by send_attendance_reminders
    to push "are you still there?" nudges for long-open sessions."""
    staff = models.ForeignKey('accounts.StaffProfile', on_delete=models.CASCADE, related_name='push_subscriptions')
    endpoint = models.URLField(max_length=500, unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.staff} push subscription ({self.created_at:%Y-%m-%d})'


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
