from django.contrib import admin

from .models import (
    AIReportInsight,
    ChannelIntegration,
    ChannelReservation,
    ChannelSyncLog,
    DynamicRateRule,
    NotificationLog,
    NotificationTemplate,
)


@admin.register(ChannelIntegration)
class ChannelIntegrationAdmin(admin.ModelAdmin):
    list_display = ('display_name', 'provider', 'property', 'status', 'sync_enabled', 'last_sync_at')
    list_filter = ('provider', 'status', 'sync_enabled', 'property')
    search_fields = ('display_name', 'external_property_id')


@admin.register(ChannelSyncLog)
class ChannelSyncLogAdmin(admin.ModelAdmin):
    list_display = ('integration', 'direction', 'status', 'records_processed', 'created_at')
    list_filter = ('direction', 'status', 'created_at')


@admin.register(ChannelReservation)
class ChannelReservationAdmin(admin.ModelAdmin):
    list_display = ('guest_name', 'property', 'integration', 'external_id', 'check_in_date', 'status')
    list_filter = ('property', 'status', 'check_in_date')
    search_fields = ('guest_name', 'mobile_number', 'external_id')


@admin.register(NotificationTemplate)
class NotificationTemplateAdmin(admin.ModelAdmin):
    list_display = ('title', 'property', 'channel', 'event_type', 'is_active')
    list_filter = ('property', 'channel', 'event_type', 'is_active')


@admin.register(NotificationLog)
class NotificationLogAdmin(admin.ModelAdmin):
    list_display = ('recipient', 'property', 'channel', 'status', 'created_at')
    list_filter = ('property', 'channel', 'status', 'created_at')


@admin.register(DynamicRateRule)
class DynamicRateRuleAdmin(admin.ModelAdmin):
    list_display = ('name', 'property', 'room_gender', 'date_from', 'date_to', 'base_price', 'adjustment_type', 'adjustment_value')
    list_filter = ('property', 'room_gender', 'adjustment_type', 'is_active')


@admin.register(AIReportInsight)
class AIReportInsightAdmin(admin.ModelAdmin):
    list_display = ('title', 'property', 'insight_type', 'confidence', 'status', 'generated_at')
    list_filter = ('property', 'insight_type', 'status')
