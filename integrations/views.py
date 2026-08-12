from django.contrib import messages
from django.shortcuts import redirect, render

from accounts.permissions import role_required, scope_queryset
from audit.utils import log_action

from .forms import ChannelIntegrationForm, DynamicRateRuleForm, NotificationLogForm, NotificationTemplateForm
from .models import (
    AIReportInsight,
    ChannelIntegration,
    ChannelReservation,
    ChannelSyncLog,
    DynamicRateRule,
    NotificationLog,
    NotificationTemplate,
)


@role_required()
def dashboard(request):
    sync_logs = scope_queryset(request, ChannelSyncLog.objects.select_related('integration'), field='integration__property')
    context = {
        'channels': scope_queryset(request, ChannelIntegration.objects.all()),
        'sync_logs': sync_logs[:12],
        'reservations': scope_queryset(request, ChannelReservation.objects.select_related('integration'))[:12],
        'rate_rules': scope_queryset(request, DynamicRateRule.objects.all())[:12],
        'templates': scope_queryset(request, NotificationTemplate.objects.all())[:12],
        'notifications': scope_queryset(request, NotificationLog.objects.select_related('guest', 'stay'))[:12],
        'insights': scope_queryset(request, AIReportInsight.objects.all())[:8],
    }
    return render(request, 'integrations/dashboard.html', context)


@role_required(require_property=True)
def add_channel(request):
    property_obj = request.active_property
    form = ChannelIntegrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        channel = form.save(commit=False)
        channel.property = property_obj
        channel.save()
        log_action(request, 'integrations.channel_created', obj=channel, property=property_obj)
        messages.success(request, 'Channel integration saved.')
        return redirect('integrations:dashboard')
    return render(request, 'integrations/form.html', {'form': form, 'title': 'Add Channel Integration'})


@role_required(require_property=True)
def add_rate_rule(request):
    property_obj = request.active_property
    form = DynamicRateRuleForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        rule = form.save(commit=False)
        rule.property = property_obj
        rule.save()
        log_action(request, 'integrations.rate_rule_created', obj=rule, property=property_obj)
        messages.success(request, 'Dynamic rate rule saved.')
        return redirect('integrations:dashboard')
    return render(request, 'integrations/form.html', {'form': form, 'title': 'Add Dynamic Rate Rule'})


@role_required(require_property=True)
def add_template(request):
    property_obj = request.active_property
    form = NotificationTemplateForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        template = form.save(commit=False)
        template.property = property_obj
        template.save()
        log_action(request, 'integrations.notification_template_created', obj=template, property=property_obj)
        messages.success(request, 'Notification template saved.')
        return redirect('integrations:dashboard')
    return render(request, 'integrations/form.html', {'form': form, 'title': 'Add Notification Template'})


@role_required(require_property=True)
def log_notification(request):
    property_obj = request.active_property
    form = NotificationLogForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        notification = form.save(commit=False)
        notification.property = property_obj
        notification.created_by = request.user
        notification.save()
        log_action(request, 'integrations.notification_logged', obj=notification, property=property_obj)
        messages.success(request, 'Notification log saved.')
        return redirect('integrations:dashboard')
    return render(request, 'integrations/form.html', {'form': form, 'title': 'Log Notification'})
