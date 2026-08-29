from django.contrib import admin

from .models import AttendanceRecord, StaffPayout, StaffPropertyAssignment


@admin.register(StaffPropertyAssignment)
class StaffPropertyAssignmentAdmin(admin.ModelAdmin):
    list_display = ('staff', 'property', 'attendance_mode', 'is_active', 'assigned_by', 'created_at')
    list_filter = ('attendance_mode', 'property', 'is_active')
    search_fields = ('staff__user__username', 'property__name')


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(admin.ModelAdmin):
    list_display = ('staff', 'property', 'date', 'clock_in_at', 'clock_out_at')
    list_filter = ('property', 'date')
    search_fields = ('staff__user__username', 'property__name')


@admin.register(StaffPayout)
class StaffPayoutAdmin(admin.ModelAdmin):
    list_display = ('staff', 'property', 'period_start', 'period_end', 'amount', 'paid_on', 'created_by')
    list_filter = ('property', 'paid_on')
    search_fields = ('staff__user__username',)
