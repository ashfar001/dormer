from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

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


def _staff_property(user):
    profile = getattr(user, 'staff_profile', None)
    return getattr(profile, 'property', None)


def _scope(queryset, user):
    property_obj = _staff_property(user)
    if property_obj and not user.is_superuser:
        return queryset.filter(property=property_obj)
    return queryset


@login_required
def dashboard(request):
    sync_logs = ChannelSyncLog.objects.select_related('integration')
    property_obj = _staff_property(request.user)
    if property_obj and not request.user.is_superuser:
        sync_logs = sync_logs.filter(integration__property=property_obj)
    context = {
        'channels': _scope(ChannelIntegration.objects.all(), request.user),
        'sync_logs': sync_logs[:12],
        'reservations': _scope(ChannelReservation.objects.select_related('integration'), request.user)[:12],
        'rate_rules': _scope(DynamicRateRule.objects.all(), request.user)[:12],
        'templates': _scope(NotificationTemplate.objects.all(), request.user)[:12],
        'notifications': _scope(NotificationLog.objects.select_related('guest', 'stay'), request.user)[:12],
        'insights': _scope(AIReportInsight.objects.all(), request.user)[:8],
    }
    return render(request, 'integrations/dashboard.html', context)


@login_required
def add_channel(request):
    property_obj = _staff_property(request.user)
    form = ChannelIntegrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        channel = form.save(commit=False)
        channel.property = property_obj
        channel.save()
        log_action(request, 'integrations.channel_created', obj=channel, property=property_obj)
        messages.success(request, 'Channel integration saved.')
        return redirect('integrations:dashboard')
    return render(request, 'integrations/form.html', {'form': form, 'title': 'Add Channel Integration'})


@login_required
def add_rate_rule(request):
    property_obj = _staff_property(request.user)
    form = DynamicRateRuleForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        rule = form.save(commit=False)
        rule.property = property_obj
        rule.save()
        log_action(request, 'integrations.rate_rule_created', obj=rule, property=property_obj)
        messages.success(request, 'Dynamic rate rule saved.')
        return redirect('integrations:dashboard')
    return render(request, 'integrations/form.html', {'form': form, 'title': 'Add Dynamic Rate Rule'})


@login_required
def add_template(request):
    property_obj = _staff_property(request.user)
    form = NotificationTemplateForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        template = form.save(commit=False)
        template.property = property_obj
        template.save()
        log_action(request, 'integrations.notification_template_created', obj=template, property=property_obj)
        messages.success(request, 'Notification template saved.')
        return redirect('integrations:dashboard')
    return render(request, 'integrations/form.html', {'form': form, 'title': 'Add Notification Template'})


@login_required
def log_notification(request):
    property_obj = _staff_property(request.user)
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
