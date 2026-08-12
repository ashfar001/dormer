"""
Business logic for loyalty discount redemption — kept out of views so it's
testable independent of request/response handling, the same separation
guests/services.py uses for check-in state transitions.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, Sum
from django.utils import timezone

from finance.models import Payment
from guests.models import GuestStay
from guests.otp_service import check_rate_limit, generate_otp

from . import otp as otp_module
from .models import CouponRedemption, LoyaltyBookingSourceRule, LoyaltyDiscountTier

DAILY_SEND_CACHE_PREFIX = 'loyalty_otp_daily'


class RedemptionError(Exception):
    """Any reason a redemption attempt can't proceed — caught in the view
    and shown to the receptionist as an error partial/message."""


def guest_stats(guest):
    """(stay_count, total_spend) for *guest*.

    stay_count only counts *completed* stays (status=CHECKED_OUT) — an
    in-progress stay (including the one currently being checked out, which
    is what triggers a redemption in the first place) has not "completed"
    yet and must not count toward a completed-stays threshold. Rejected/
    pending/cancelled stays never count either, since they're excluded by
    the same status filter.

    total_spend is not restricted the same way: it sums every COLLECTED
    payment and purchase regardless of which stay they're tied to (already
    excludes voided/refunded/pending via the status filters below) — money
    actually collected from a guest is real lifetime spend the moment it's
    collected, independent of whether the stay it was collected during has
    been checked out yet.
    """
    stay_count = GuestStay.objects.filter(guest=guest, status=GuestStay.Status.CHECKED_OUT).count()

    from inventory.models import GuestPurchase

    direct_payments = Payment.objects.filter(
        guest=guest, status=Payment.Status.COLLECTED,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
    stay_payments = Payment.objects.filter(
        stay__guest=guest, status=Payment.Status.COLLECTED,
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
    purchase_total = GuestPurchase.objects.filter(
        guest=guest, payment_status=GuestPurchase.PaymentStatus.COLLECTED,
    ).aggregate(total=Sum('total'))['total'] or Decimal('0')

    return stay_count, direct_payments + stay_payments + purchase_total


def best_tier_for_stats(stay_count, total_spend, tiers=None):
    """Highest-discount active tier *stay_count*/*total_spend* qualifies
    for. Pass a pre-fetched `tiers` iterable (ordered by -discount_percent)
    when computing this for many guests at once, to avoid re-querying the
    (small) tier table per guest."""
    if tiers is None:
        tiers = LoyaltyDiscountTier.objects.filter(active=True).order_by('-discount_percent')
    else:
        tiers = sorted(tiers, key=lambda t: t.discount_percent, reverse=True)
    for tier in tiers:
        if tier.guest_qualifies(stay_count, total_spend):
            return tier
    return None


def source_eligibility_map():
    """{booking_source: enabled} for every configured rule. A source with
    no row is treated as enabled (see LoyaltyBookingSourceRule docstring);
    callers should use `is_booking_source_eligible` for a single lookup,
    or this map when bulk-checking many guests at once."""
    return dict(LoyaltyBookingSourceRule.objects.values_list('booking_source', 'enabled'))


def is_booking_source_eligible(booking_source, source_map=None):
    if source_map is None:
        source_map = source_eligibility_map()
    return source_map.get(booking_source, True)


def best_eligible_tier(guest):
    stay_count, total_spend = guest_stats(guest)
    return best_tier_for_stats(stay_count, total_spend)


def current_active_stay(guest, property_obj):
    """The guest's "current bill" — their approved (checked-in) stay at
    this property. None if they have no current stay here."""
    if property_obj is None:
        return None
    return guest.stays.filter(status=GuestStay.Status.APPROVED, property=property_obj).first()


def is_eligible_for_discount(guest, stay, tiers=None, source_map=None):
    """The single eligibility gate used everywhere (badge, eligibility API,
    redemption page, OTP send) — combines booking-source rules with tier
    history so nothing checks tier eligibility without also checking the
    source gate, or vice versa.

    Returns (eligible: bool, tier: LoyaltyDiscountTier | None, reason: str | None).
    """
    if not is_booking_source_eligible(stay.booking_source, source_map):
        return False, None, 'Loyalty discounts are disabled for this booking source.'

    stay_count, total_spend = guest_stats(guest)
    tier = best_tier_for_stats(stay_count, total_spend, tiers=tiers)
    if tier is None:
        return False, None, 'This guest does not currently qualify for a loyalty discount.'
    return True, tier, None


def verified_discount_for_stay(stay):
    """(redemption, discount_amount) for *stay*'s currently VERIFIED
    redemption, or (None, Decimal('0')) if it has none. Shared by
    guests/billing.py::build_folio (display) and
    guests/services.py::compute_stay_balance (the actual checkout
    calculation) so both always agree on what's owed.
    """
    redemption = CouponRedemption.objects.filter(
        stay=stay, status=CouponRedemption.Status.VERIFIED,
    ).select_related('tier').first()
    if redemption is None:
        return None, Decimal('0')
    return redemption, redemption.discount_percent_applied


def apply_discount_to_subtotal(subtotal, stay):
    """subtotal, minus this stay's verified discount percent, as a
    (discount_amount, discounted_total) pair. Kept as one function so the
    "percent of *current* subtotal" math is identical everywhere it's used."""
    redemption, percent = verified_discount_for_stay(stay)
    if redemption is None:
        return None, Decimal('0'), subtotal
    discount_amount = (subtotal * percent / Decimal('100')).quantize(Decimal('0.01'))
    return redemption, discount_amount, subtotal - discount_amount


def start_redemption(guest, stay, staff_user):
    """Validate eligibility + every guardrail and stage a fresh OTP.

    Returns the CouponRedemption a code was just generated and delivered
    for. Raises RedemptionError (with a receptionist-facing message) on
    any failure — no OTP is sent and no redemption is created/mutated.
    """
    if CouponRedemption.objects.filter(stay=stay, status=CouponRedemption.Status.VERIFIED).exists():
        raise RedemptionError('This stay has already redeemed a loyalty discount.')

    eligible, tier, reason = is_eligible_for_discount(guest, stay)
    if not eligible:
        raise RedemptionError(reason)

    allowed, error = check_rate_limit(guest.mobile_number)
    if not allowed:
        raise RedemptionError(error)

    today = timezone.localdate().isoformat()
    daily_key = f'{DAILY_SEND_CACHE_PREFIX}:{guest.mobile_number}:{today}'
    daily_limit = getattr(settings, 'LOYALTY_OTP_DAILY_LIMIT', 10)
    daily_count = cache.get(daily_key, 0)
    if daily_count >= daily_limit:
        raise RedemptionError('Daily OTP limit reached for this guest. Please try again tomorrow.')

    redemption = CouponRedemption.objects.filter(stay=stay, status=CouponRedemption.Status.PENDING).first()
    cooldown_seconds = getattr(settings, 'LOYALTY_OTP_RESEND_COOLDOWN_SECONDS', 60)
    if redemption and redemption.otp_created_at:
        elapsed_ready_at = redemption.otp_created_at + timedelta(seconds=cooldown_seconds)
        if timezone.now() < elapsed_ready_at:
            raise RedemptionError('Please wait a minute before requesting another OTP.')

    if redemption is None:
        redemption = CouponRedemption(
            guest=guest, stay=stay, tier=tier,
            discount_percent_applied=tier.discount_percent,
        )

    code = generate_otp()
    otp_module.set_otp(redemption, code)
    redemption.save()

    cache.set(daily_key, daily_count + 1, timeout=86400)
    otp_module.deliver_otp(guest.mobile_number, code, property_obj=stay.property)
    return redemption


def eligible_guest_count():
    """How many distinct guests currently qualify for *some* active tier,
    based on their history alone (no property/booking-source filter — this
    is a portfolio-wide "how many loyal guests do we have" figure for the
    Super Admin dashboard, not a per-redemption eligibility check)."""
    from inventory.models import GuestPurchase

    stay_counts = dict(
        GuestStay.objects.filter(status=GuestStay.Status.CHECKED_OUT)
        .values('guest_id').annotate(total=Count('id')).values_list('guest_id', 'total')
    )
    spend = {}
    for row in Payment.objects.filter(status=Payment.Status.COLLECTED).values('guest_id').annotate(total=Sum('amount')):
        if row['guest_id'] is not None:
            spend[row['guest_id']] = spend.get(row['guest_id'], Decimal('0')) + (row['total'] or Decimal('0'))
    for row in Payment.objects.filter(stay__isnull=False, status=Payment.Status.COLLECTED).values('stay__guest_id').annotate(total=Sum('amount')):
        gid = row['stay__guest_id']
        spend[gid] = spend.get(gid, Decimal('0')) + (row['total'] or Decimal('0'))
    for row in GuestPurchase.objects.filter(payment_status=GuestPurchase.PaymentStatus.COLLECTED).values('guest_id').annotate(total=Sum('total')):
        gid = row['guest_id']
        spend[gid] = spend.get(gid, Decimal('0')) + (row['total'] or Decimal('0'))

    tiers = list(LoyaltyDiscountTier.objects.filter(active=True).order_by('-discount_percent'))
    if not tiers:
        return 0
    guest_ids = set(stay_counts) | set(spend)
    return sum(
        1 for gid in guest_ids
        if best_tier_for_stats(stay_counts.get(gid, 0), spend.get(gid, Decimal('0')), tiers=tiers)
    )


def dashboard_stats():
    """Figures for the Super Admin "Loyalty Overview" panel."""
    today = timezone.localdate()
    verified = CouponRedemption.objects.filter(status=CouponRedemption.Status.VERIFIED)

    today_qs = verified.filter(redeemed_at__date=today)
    month_qs = verified.filter(redeemed_at__year=today.year, redeemed_at__month=today.month)

    most_used = (
        verified.values('tier__name')
        .annotate(total=Count('id'))
        .order_by('-total')
        .first()
    )

    return {
        'active_tier_count': LoyaltyDiscountTier.objects.filter(active=True).count(),
        'eligible_guest_count': eligible_guest_count(),
        'redeemed_today_count': today_qs.count(),
        'redeemed_today_value': today_qs.aggregate(total=Sum('discount_amount'))['total'] or Decimal('0'),
        'redeemed_month_count': month_qs.count(),
        'redeemed_month_value': month_qs.aggregate(total=Sum('discount_amount'))['total'] or Decimal('0'),
        'total_discount_value': verified.aggregate(total=Sum('discount_amount'))['total'] or Decimal('0'),
        'most_used_tier': most_used['tier__name'] if most_used else None,
        'recent_redemptions': verified.select_related('guest', 'stay', 'tier', 'redeemed_by').order_by('-redeemed_at')[:8],
    }


def void_redemption(redemption, staff_user, reason):
    """Super Admin correction path: reverse a mistakenly-verified
    redemption. There is no automatic trigger for this anywhere (no
    "reopen checkout" flow exists in this codebase) — it's a deliberate,
    audited action from the Redemption History screen. Voiding frees the
    stay to be redeemed again (the UniqueConstraint only blocks a second
    VERIFIED row, not a voided one)."""
    if redemption.status != CouponRedemption.Status.VERIFIED:
        raise RedemptionError('Only a verified redemption can be voided.')
    redemption.status = CouponRedemption.Status.VOIDED
    redemption.voided_by = staff_user
    redemption.voided_at = timezone.now()
    redemption.void_reason = reason
    redemption.save(update_fields=['status', 'voided_by', 'voided_at', 'void_reason', 'updated_at'])
    return redemption
