"""
OTP hashing/verification for loyalty discount redemption.

Mirrors guests/otp_service.py's hash-and-compare approach (sha256 hash
only, hmac constant-time compare, never stores the plaintext code) but
operates on CouponRedemption directly instead of GuestCheckinSession, since
each redemption attempt carries its own local otp_* fields rather than
sharing one session's.

Two deliberate departures from guests/otp_service.py, both required by this
feature's constraints:

- deliver_otp() below never writes the plaintext code anywhere — not even
  the production NotificationLog fallback. guests/otp_service.deliver_otp()
  currently *does* embed the code in NotificationLog.message in production
  (there's no real SMS gateway wired up yet — see its docstring), which is
  fine for a check-in OTP reception reads off-screen, but is exactly the
  "log the OTP in plaintext" outcome this feature must never produce for a
  discount-gating code. Same "no SMS provider configured yet" limitation
  applies here (nothing new to this feature — see doc.md's deferred-items
  list), it just never leaks the code into a place staff could read it.
- No DEBUG dev-shortcut. guests/otp_service.py always accepts
  settings.OTP_DEV_SHORTCUT in DEBUG; this OTP gates a real discount on the
  guest's bill, so it goes through full hash/expiry/attempt checking in
  every environment. Tests exercise the real path by monkeypatching
  deliver_otp() to capture the code, the way you'd intercept an outbound
  SMS in a real test suite.
"""

import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from guests.otp_service import generate_otp  # noqa: F401 — re-exported for callers

__all__ = ['generate_otp', 'hash_otp', 'set_otp', 'is_expired', 'verify', 'deliver_otp']


def hash_otp(code):
    return hashlib.sha256(code.encode('utf-8')).hexdigest()


def set_otp(redemption, code, now=None):
    """Hash and stage *code* on *redemption* (caller is responsible for save()).

    Resets the failed-attempt counter — a fresh OTP means a fresh budget.
    """
    redemption.otp_code = hash_otp(code)
    redemption.otp_created_at = now or timezone.now()
    redemption.otp_attempts = 0


def is_expired(redemption):
    if not redemption.otp_created_at:
        return True
    expiry_seconds = getattr(settings, 'OTP_EXPIRY_SECONDS', 300)
    return timezone.now() > redemption.otp_created_at + timedelta(seconds=expiry_seconds)


def verify(redemption, code, redeemed_by=None):
    """
    Validate *code* against *redemption*.

    Returns (success: bool, error_message: str | None). On success the
    redemption is marked VERIFIED and the stored hash is cleared so the
    same code cannot be replayed.
    """
    from .models import CouponRedemption

    if redemption.status != CouponRedemption.Status.PENDING:
        return False, 'This redemption is no longer pending an OTP.'

    if is_expired(redemption):
        redemption.status = CouponRedemption.Status.EXPIRED
        redemption.save(update_fields=['status', 'updated_at'])
        return False, 'OTP expired. Please request a new OTP.'

    max_attempts = getattr(settings, 'OTP_VERIFY_MAX_ATTEMPTS', 5)
    if redemption.otp_attempts >= max_attempts:
        redemption.status = CouponRedemption.Status.FAILED
        redemption.save(update_fields=['status', 'updated_at'])
        return False, 'Too many incorrect attempts. Please request a new OTP.'

    if not redemption.otp_code or not hmac.compare_digest(hash_otp(code), redemption.otp_code):
        redemption.otp_attempts += 1
        remaining = max_attempts - redemption.otp_attempts
        if remaining <= 0:
            redemption.status = CouponRedemption.Status.FAILED
            redemption.save(update_fields=['otp_attempts', 'status', 'updated_at'])
            return False, 'Too many incorrect attempts. Please request a new OTP.'
        redemption.save(update_fields=['otp_attempts', 'updated_at'])
        return False, f'Incorrect OTP. {remaining} attempt{"s" if remaining != 1 else ""} remaining.'

    redemption.otp_verified = True
    redemption.otp_code = ''
    redemption.status = CouponRedemption.Status.VERIFIED
    redemption.redeemed_at = timezone.now()
    if redeemed_by is not None:
        redemption.redeemed_by = redeemed_by
    redemption.save(update_fields=['otp_verified', 'otp_code', 'status', 'redeemed_at', 'redeemed_by', 'updated_at'])
    return True, None


def deliver_otp(mobile_number, otp_code, property_obj=None):
    """
    Send the OTP to the guest's phone. Never persists or returns the
    plaintext code — the receptionist-facing side of this feature must
    never be able to read it back.

    Development: prints to the console only (a local dev convenience, not
    reachable by staff through the app itself).
    Production: no SMS provider is wired up yet (same known limitation as
    guests/otp_service.py — see its docstring), so this only records that a
    send happened, with the code redacted, instead of raising.
    """
    if settings.DEBUG:
        print(
            f'\n'
            f'  ╔══════════════════════════════════════╗\n'
            f'  ║  LOYALTY DISCOUNT OTP                ║\n'
            f'  ║                                      ║\n'
            f'  ║  Mobile : {mobile_number:<26s} ║\n'
            f'  ║  OTP    : {otp_code:<26s} ║\n'
            f'  ║                                      ║\n'
            f'  ╚══════════════════════════════════════╝\n'
        )
        return

    if property_obj is None:
        return
    from integrations.models import NotificationLog, NotificationTemplate

    NotificationLog.objects.create(
        property=property_obj,
        channel=NotificationTemplate.Channel.SMS,
        recipient=mobile_number,
        message='Loyalty discount verification code sent by SMS.',
        status=NotificationLog.Status.QUEUED,
    )
