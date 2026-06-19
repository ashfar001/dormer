from django.contrib import admin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ('action', 'actor', 'property', 'object_label', 'created_at')
    list_filter = ('action', 'property', 'created_at')
    search_fields = ('action', 'object_label', 'actor__username')
    readonly_fields = ('created_at',)
