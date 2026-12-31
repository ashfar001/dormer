""""Are you still there?" push reminders for long-open attendance sessions.

Kept separate from the management command so the logic is testable without
going through `call_command`, matching how state-transition logic in
`guests/services.py` is kept out of its management commands/views."""

import json
import logging

import requests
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
            timeout=6,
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
    except requests.RequestException as exc:
        logger.warning('Push to %s failed: %s', subscription.staff, exc)
        return False, 'The notification service could not be reached.'


def ask_if_here(record):
    """Ask this person's phones to confirm they are at work. Tapping opens
    the attendance page, which checks the location. Returns whether it was sent."""
    subscriptions = list(PushSubscription.objects.filter(staff=record.staff_id))
    if not subscriptions:
        return False
    asked_before, now = record.last_reminder_at, timezone.now()
    this_shift = AttendanceRecord.objects.filter(pk=record.pk, clock_out_at__isnull=True)
    # Claimed first: two runs at the same moment must not ask twice.
    if not this_shift.filter(last_reminder_at=asked_before).update(last_reminder_at=now):
        return False
    payload = {
        'title': 'Are you at work?',
        'body': f'Tap to confirm you are at {record.property.name}.',
        'tag': f'attendance-reminder-{record.pk}',
        'url': '/attendance/me/?check=1',
    }
    # A list, so that every device is asked and not only the first that works.
    if any([_send_push(subscription, payload)[0] for subscription in subscriptions]):
        record.last_reminder_at = now
        return True
    this_shift.filter(last_reminder_at=now).update(last_reminder_at=asked_before)
    return False


def send_reminder_pushes():
    """Ask everyone who is due (AttendanceRecord.due_for_reminder), and flag
    shifts open past FLAG_AFTER_HOURS. Returns (asked, flagged)."""
    reminded = flagged = 0
    for record in AttendanceRecord.objects.open_shifts().select_related('staff__user', 'property'):
        if record.due_for_reminder() and ask_if_here(record):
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
                     'they need to tap "Turn on notifications" on their phone first.',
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
