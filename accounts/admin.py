from django.contrib import admin

from .models import StaffProfile


@admin.register(StaffProfile)
class StaffProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'role', 'property', 'last_seen_at')
    list_filter = ('role', 'property')
    search_fields = ('user__username', 'user__email', 'last_action')
