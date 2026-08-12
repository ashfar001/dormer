from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models


class LoyaltyDiscountTier(models.Model):
    """A configurable discount band — the entire loyalty program is defined
    by rows of this model, managed from the Dormer Super Admin panel
    (loyalty:admin-tiers), never hardcoded in view/service code.
    """

    class Condition(models.TextChoices):
        STAYS = 'stays', 'Completed stays only'
        SPEND = 'spend', 'Lifetime spend only'
        EITHER = 'either', 'Either condition'
        BOTH = 'both', 'Both conditions'

    name = models.CharField(max_length=80)
    description = models.CharField(max_length=200, blank=True)
    min_stays = models.PositiveIntegerField(
        null=True, blank=True,
        help_text='Minimum completed (checked-out) stays required.',
    )
    min_spend = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)],
        help_text='Minimum lifetime spend (room + purchases) required.',
    )
    condition = models.CharField(
        max_length=8, choices=Condition.choices, default=Condition.EITHER,
        help_text='Which threshold(s) below the guest must meet.',
    )
    discount_percent = models.DecimalField(
        max_digits=5, decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    active = models.BooleanField(default=True)
    # Manual display/tie-break ordering in the admin tier list — the
    # *best* tier a guest qualifies for is still always the highest
    # discount_percent among qualifying tiers (see loyalty.services), not
    # this field; this only controls how tiers are listed for admins.
    priority = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['priority', '-discount_percent']

    def __str__(self):
        return f'{self.name} ({self.discount_percent}%)'

    @property
    def requirement_label(self):
        parts = []
        if self.min_stays is not None:
            parts.append(f'{self.min_stays} stay{"s" if self.min_stays != 1 else ""}')
        if self.min_spend is not None:
            parts.append(f'₹{self.min_spend:,.0f} spend')
        if not parts:
            return 'Unreachable (no threshold set)'
        joiner = {
            self.Condition.EITHER: ' or ',
            self.Condition.BOTH: ' and ',
        }.get(self.condition, ' or ')
        return joiner.join(parts) if len(parts) == 2 else parts[0]

    def guest_qualifies(self, stay_count, total_spend):
        if not self.active:
            return False
        if self.min_stays is None and self.min_spend is None:
            return False

        meets_stays = self.min_stays is not None and stay_count >= self.min_stays
        meets_spend = self.min_spend is not None and total_spend >= self.min_spend

        if self.condition == self.Condition.STAYS:
            return self.min_stays is not None and meets_stays
        if self.condition == self.Condition.SPEND:
            return self.min_spend is not None and meets_spend
        if self.condition == self.Condition.BOTH:
            # A threshold that isn't configured on this tier can't be part
            # of "both" — fall back to whichever threshold(s) actually exist.
            outcomes = [
                met for configured, met in ((self.min_stays is not None, meets_stays), (self.min_spend is not None, meets_spend))
                if configured
            ]
            return bool(outcomes) and all(outcomes)
        # EITHER (default): any threshold that's configured and met is enough.
        return meets_stays or meets_spend


class LoyaltyBookingSourceRule(models.Model):
    """Whether loyalty discounts apply to guests who arrived via a given
    booking source — configured from the Dormer Super Admin panel
    (loyalty:admin-sources). A source with no row here defaults to
    eligible (see loyalty.services.is_booking_source_eligible); a data
    migration seeds one row per known source so admins see a complete
    toggle list immediately.

    Uses the same BookingSource choices already on GuestStay/
    GuestCheckinSession — there is no separate "QR check-in" source in
    this codebase's data model. A guest who self-checks in via the QR
    flow with no linked OTA booking is recorded as booking_source=WALK_IN,
    same as a guest a receptionist books in directly, so the "Walk-in"
    toggle governs both.
    """

    booking_source = models.CharField(max_length=24, unique=True)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['booking_source']

    def __str__(self):
        return f'{self.get_booking_source_display()} — {"Enabled" if self.enabled else "Disabled"}'

    def get_booking_source_display(self):
        from guests.models import GuestCheckinSession
        return dict(GuestCheckinSession.BookingSource.choices).get(self.booking_source, self.booking_source)


class CouponRedemption(models.Model):
    """One loyalty-discount redemption attempt against a guest's current
    stay — pending the moment an OTP is sent, verified the moment the
    receptionist enters the code the guest read out. This row (rather than
    a persisted invoice line — this codebase computes folios on the fly,
    see guests/billing.py) is the audit record and the single source of
    truth for whether a stay's bill should reflect a discount.

    The otp_* fields mirror guests.GuestCheckinSession's OTP fields
    (guests/otp_service.py) but live here instead: each redemption attempt
    needs its own independent OTP lifecycle, and a guest can have many
    attempts (across different stays, or a resend) without cross-talk.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        VERIFIED = 'verified', 'Verified'
        EXPIRED = 'expired', 'Expired'
        FAILED = 'failed', 'Failed'
        VOIDED = 'voided', 'Voided'

    guest = models.ForeignKey('guests.Guest', on_delete=models.CASCADE, related_name='loyalty_redemptions')
    # "Current bill/folio" in this codebase is the guest's active GuestStay
    # (there is no separate persisted Invoice/Folio model) — see
    # guests/billing.py::build_folio, which this discount plugs into.
    stay = models.ForeignKey('guests.GuestStay', on_delete=models.CASCADE, related_name='loyalty_redemptions')
    tier = models.ForeignKey(LoyaltyDiscountTier, on_delete=models.PROTECT, related_name='redemptions')
    discount_percent_applied = models.DecimalField(max_digits=5, decimal_places=2)
    # ₹ amount actually discounted, snapshotted at the moment of successful
    # verification (subtotal-at-that-instant × percent) — kept alongside
    # the percent because the stay's subtotal can keep changing afterwards
    # (more purchases added), which would otherwise make historical
    # reporting ("total discount value today") drift retroactively.
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    redeemed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    redeemed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)

    # Set only if a Super Admin voids an already-verified redemption (e.g.
    # the checkout it was applied to needs correcting) — there is no
    # "reopen checkout" workflow elsewhere in this codebase to hook into,
    # so this is a deliberate, audited admin correction path rather than an
    # automatic reversal.
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=220, blank=True)

    # Stores a SHA-256 hash of the OTP, never the plaintext code. Cleared on
    # successful verification so the code cannot be replayed.
    otp_code = models.CharField(max_length=64, blank=True)
    otp_created_at = models.DateTimeField(null=True, blank=True)
    otp_verified = models.BooleanField(default=False)
    otp_attempts = models.PositiveSmallIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['guest', 'status']),
            models.Index(fields=['stay', 'status']),
        ]
        constraints = [
            # Belt-and-braces alongside the application-level checks in
            # loyalty.services: a stay can only ever have one *verified*
            # redemption at a time. Pending/expired/failed/voided attempts
            # are unrestricted history and don't count against this — a
            # voided redemption deliberately frees the stay to be redeemed
            # again.
            models.UniqueConstraint(
                fields=['stay'],
                condition=models.Q(status='verified'),
                name='loyalty_one_verified_redemption_per_stay',
            ),
        ]
        permissions = [
            ('can_redeem_discount', 'Can redeem loyalty discount for a guest'),
        ]

    def __str__(self):
        return f'{self.guest} — {self.tier} ({self.get_status_display()})'
