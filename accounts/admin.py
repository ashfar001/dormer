from django.contrib import admin

from .models import StaffPreset, StaffProfile


@admin.register(StaffProfile)
class StaffProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'property', 'last_seen_at')
    list_filter = ('role', 'property')
    search_fields = ('user__username', 'user__email', 'last_action')


@admin.register(StaffPreset)
class StaffPresetAdmin(admin.ModelAdmin):
    list_display = ('name', 'role', 'property', 'is_active', 'created_by', 'created_at')
    list_filter = ('role', 'property', 'is_active')
    search_fields = ('name', 'description')
