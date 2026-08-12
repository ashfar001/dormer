from django.contrib import admin

from .models import StaffPreset, StaffProfile


@admin.register(StaffProfile)
class StaffProfileAdmin(admin.ModelAdmin):
    """The actual staff-to-property assignment surface. Every user gets a
    StaffProfile automatically (it's a OneToOneField), so "assigning" a
    staff member to a property means editing their existing profile's
    `property`/`role` here — not creating a new record — hence
    list_editable rather than an add-heavy inline workflow.
    """
    list_display = ('user', 'role', 'property', 'attendance_enabled', 'last_seen_at')
    list_editable = ('role', 'property')
    list_filter = ('role', 'property', 'attendance_enabled')
    search_fields = ('user__username', 'user__email', 'last_action')
    autocomplete_fields = ['user', 'property']
    ordering = ('property__name', 'user__username')


@admin.register(StaffPreset)
class StaffPresetAdmin(admin.ModelAdmin):
    list_display = ('name', 'role', 'property', 'is_active', 'created_by', 'created_at')
    list_filter = ('role', 'property', 'is_active')
    search_fields = ('name', 'description')
