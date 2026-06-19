from django import forms

from .models import ChannelIntegration, DynamicRateRule, NotificationLog, NotificationTemplate


class ChannelIntegrationForm(forms.ModelForm):
    class Meta:
        model = ChannelIntegration
        fields = ['provider', 'display_name', 'external_property_id', 'api_key_label', 'status', 'sync_enabled', 'notes']


class DynamicRateRuleForm(forms.ModelForm):
    class Meta:
        model = DynamicRateRule
        fields = [
            'name',
            'room_gender',
            'date_from',
            'date_to',
            'base_price',
            'adjustment_type',
            'adjustment_value',
            'min_occupancy_percent',
            'max_occupancy_percent',
            'is_active',
        ]
        widgets = {
            'date_from': forms.DateInput(attrs={'type': 'date'}),
            'date_to': forms.DateInput(attrs={'type': 'date'}),
        }


class NotificationTemplateForm(forms.ModelForm):
    class Meta:
        model = NotificationTemplate
        fields = ['channel', 'event_type', 'title', 'body', 'is_active']


class NotificationLogForm(forms.ModelForm):
    class Meta:
        model = NotificationLog
        fields = ['channel', 'recipient', 'message', 'status']
