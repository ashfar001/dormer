""""Are you still there?" push reminders for long-open attendance sessions.

Kept separate from the management command so the logic is testable without
going through `call_command`, matching how state-transition logic in
`guests/services.py` is kept out of its management commands/views."""

import json
import logging

from django.conf import settings
from django.utils import timezone
from pywebpush import WebPushException, webpush

from .models import AttendanceRecord, PushSubscription

logger = logging.getLogger(__name__)


def _send_push(subscription, payload):
    """Returns (ok, error_detail). error_detail is None on success, else a
    short human-readable reason (used by the manager "test notification"
    button; send_reminder_pushes only cares about the bool)."""
    try:
        webpush(
            subscription_info={
                'endpoint': subscription.endpoint,
                'keys': {'p256dh': subscription.p256dh, 'auth': subscription.auth},
            },
            data=json.dumps(payload),
            vapid_private_key=settings.VAPID_PRIVATE_KEY,
            vapid_claims={'sub': f'mailto:{settings.VAPID_ADMIN_EMAIL}'},
        )
        return True, None
    except WebPushException as exc:
        status_code = getattr(exc.response, 'status_code', None)
        if status_code in (404, 410):
            # The browser/OS says this subscription no longer exists
            # (uninstalled, permission revoked, endpoint expired) — stop
            # trying it.
            subscription.delete()
            detail = 'Subscription expired/revoked — removed.'
        else:
            logger.warning('Push to %s failed: %s', subscription.staff, exc)
            detail = f'HTTP {status_code}: {exc}' if status_code else str(exc)
        return False, detail


def send_reminder_pushes():
    """For every open AttendanceRecord due a reminder (see
    AttendanceRecord.due_for_reminder), push "are you still there?" to all
    of that staff member's saved devices, and flag sessions that have
    crossed FLAG_AFTER_HOURS. Returns (reminded_count, flagged_count)."""
    open_records = AttendanceRecord.objects.filter(
        clock_in_at__isnull=False, clock_out_at__isnull=True,
    ).select_related('staff__user', 'property')

    reminded = 0
    flagged = 0
    for record in open_records:
        if record.due_for_reminder():
            subscriptions = PushSubscription.objects.filter(staff=record.staff)
            hours = round(record.hours_open() or 0)
            payload = {
                'title': 'Are you still there?',
                'body': f"You're still clocked in at {record.property.name} ({hours}h) — clock out if your shift has ended.",
                'tag': f'attendance-reminder-{record.pk}',
                'url': '/attendance/me/',
            }
            any_sent = False
            for subscription in list(subscriptions):
                ok, _detail = _send_push(subscription, payload)
                if ok:
                    any_sent = True
            if any_sent:
                record.last_reminder_at = timezone.now()
                record.save(update_fields=['last_reminder_at'])
                reminded += 1

        if record.flagged_at is None and record.is_flagged_open():
            record.flagged_at = timezone.now()
            record.save(update_fields=['flagged_at'])
            flagged += 1

    return reminded, flagged


def send_test_push(staff):
    """One-off test push to every device `staff` has subscribed, bypassing
    all attendance-session logic — used by the manager-facing "Test
    notification" button to check a subscription/VAPID setup actually
    works, without waiting for a real session to go stale."""
    subscriptions = list(PushSubscription.objects.filter(staff=staff))
    if not subscriptions:
        return {
            'ok': False, 'sent': 0, 'total': 0,
            'error': 'No saved push subscription for this staff member — '
                     'they need to tap "Enable clock-out reminders" on their device first.',
        }
    payload = {
        'title': 'Test notification',
        'body': 'This is a test push from Dormer PMS — attendance reminders are working.',
        'tag': 'attendance-test-push',
        'url': '/attendance/me/',
    }
    sent = 0
    errors = []
    for subscription in subscriptions:
        ok, detail = _send_push(subscription, payload)
        if ok:
            sent += 1
        elif detail:
            errors.append(detail)
    return {'ok': sent > 0, 'sent': sent, 'total': len(subscriptions), 'errors': errors}
