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
        return True
    except WebPushException as exc:
        status_code = getattr(exc.response, 'status_code', None)
        if status_code in (404, 410):
            # The browser/OS says this subscription no longer exists
            # (uninstalled, permission revoked, endpoint expired) — stop
            # trying it.
            subscription.delete()
        else:
            logger.warning('Push to %s failed: %s', subscription.staff, exc)
        return False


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
                if _send_push(subscription, payload):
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
