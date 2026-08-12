"""
OTP Service — Development & Production OTP handling.

Public API:
    generate_otp()                → 6-digit OTP string
    verify_otp(session, code)     → (success, error_message | None)
    deliver_otp(mobile, otp)      → None  (prints in dev, SMS in prod)
    check_rate_limit(mobile)      → (allowed, error_message | None)

To switch to MSG91 in production, replace the body of deliver_otp()
with an API call. Everything else stays the same.
"""

import hashlib
import hmac
import random
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone


# ── Generate ──────────────────────────────────────────

def generate_otp():
    """Return a random 6-digit OTP string."""
    return f'{random.randint(100000, 999999)}'


def hash_otp(code):
    return hashlib.sha256(code.encode('utf-8')).hexdigest()


def set_otp(session, code, now=None):
    """Hash and stage *code* on *session* (caller is responsible for save()).

    Resets the failed-attempt counter — a fresh OTP means a fresh budget.
    """
    session.otp_code = hash_otp(code)
    session.otp_created_at = now or timezone.now()
    session.otp_attempts = 0


# ── Verify ────────────────────────────────────────────

def verify_otp(session, code):
    """
    Validate *code* against *session*.

    Returns (success: bool, error_message: str | None).
    On success the session is marked as OTP-verified and the stored hash is
    cleared so the same code cannot be replayed.
    """
    # Dev shortcut — always valid when DEBUG is on
    if settings.DEBUG and code == getattr(settings, 'OTP_DEV_SHORTCUT', '123456'):
        _mark_verified(session)
        return True, None

    # Check OTP expiry (5 minutes from otp_created_at)
    expiry_seconds = getattr(settings, 'OTP_EXPIRY_SECONDS', 300)
    if session.otp_created_at:
        otp_expiry = session.otp_created_at + timedelta(seconds=expiry_seconds)
        if timezone.now() > otp_expiry:
            return False, 'OTP expired. Please request a new OTP.'

    # Check overall session expiry
    if session.is_expired:
        session.expire()
        return False, 'Session expired. Please start over.'

    # Brute-force lockout
    max_attempts = getattr(settings, 'OTP_VERIFY_MAX_ATTEMPTS', 5)
    if session.otp_attempts >= max_attempts:
        return False, 'Too many incorrect attempts. Please request a new OTP.'

    # Validate code (constant-time compare against the stored hash)
    if not session.otp_code or not hmac.compare_digest(hash_otp(code), session.otp_code):
        session.otp_attempts += 1
        session.save(update_fields=['otp_attempts', 'updated_at'])
        return False, 'Invalid OTP.'

    _mark_verified(session)
    return True, None


def _mark_verified(session):
    """Mark the session as OTP-verified and burn the single-use code."""
    session.otp_verified = True
    session.status = session.Status.OTP_VERIFIED
    session.progress = 'otp_verified'
    session.verification_status = 'OTP verified'
    session.otp_code = ''
    session.save(update_fields=[
        'otp_verified', 'status', 'progress',
        'verification_status', 'otp_code', 'updated_at',
    ])


# ── Deliver ───────────────────────────────────────────

def deliver_otp(mobile_number, otp_code, property_obj=None):
    """
    Send the OTP to the guest.

    Development:  prints to Django console.
    Production:   no SMS provider is wired up yet (see doc.md — live SMS
                   sending is explicitly deferred), so the code is logged as
                   a NotificationLog entry instead of raising. Reception can
                   read it from the check-in detail screen and read it out
                   to the guest at the desk.
    """
    if settings.DEBUG:
        print(
            f'\n'
            f'  ╔══════════════════════════════════════╗\n'
            f'  ║  DEVELOPMENT OTP                     ║\n'
            f'  ║                                      ║\n'
            f'  ║  Mobile : {mobile_number:<26s} ║\n'
            f'  ║  OTP    : {otp_code:<26s} ║\n'
            f'  ║                                      ║\n'
            f'  ╚══════════════════════════════════════╝\n'
        )
        return

    # ── Production: no SMS provider configured. To switch to MSG91 (or any
    # other provider), replace this block with the API call — everything
    # else in this module stays the same. Until then, log the code so
    # reception can hand it to the guest manually.
    if property_obj is None:
        return
    from integrations.models import NotificationLog, NotificationTemplate

    NotificationLog.objects.create(
        property=property_obj,
        channel=NotificationTemplate.Channel.SMS,
        recipient=mobile_number,
        message=f'Dormer check-in OTP: {otp_code}',
        status=NotificationLog.Status.QUEUED,
    )


# ── Rate Limit ────────────────────────────────────────

def check_rate_limit(mobile_number):
    """
    Enforce max OTP requests per minute per mobile number.

    Returns (allowed: bool, error_message: str | None).
    """
    limit = getattr(settings, 'OTP_RATE_LIMIT', 5)
    cache_key = f'otp_rate:{mobile_number}'
    current = cache.get(cache_key, 0)

    if current >= limit:
        return False, 'Too many OTP requests. Please wait a minute.'

    cache.set(cache_key, current + 1, timeout=60)
    return True, None
