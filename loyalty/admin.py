from django.contrib import admin

from .models import CouponRedemption, LoyaltyDiscountTier


@admin.register(LoyaltyDiscountTier)
class LoyaltyDiscountTierAdmin(admin.ModelAdmin):
    list_display = ('name', 'min_stays', 'min_spend', 'discount_percent', 'active', 'updated_at')
    list_filter = ('active',)
    search_fields = ('name',)


@admin.register(CouponRedemption)
class CouponRedemptionAdmin(admin.ModelAdmin):
    list_display = ('guest', 'stay', 'tier', 'discount_percent_applied', 'status', 'redeemed_by', 'redeemed_at', 'created_at')
    list_filter = ('status', 'tier')
    search_fields = ('guest__name', 'guest__mobile_number')
    # otp_code is only ever a sha256 hash (never the plaintext code), so
    # showing it here doesn't leak anything — kept read-only because it's
    # derived state, not something an admin should hand-edit.
    readonly_fields = ('otp_code', 'otp_created_at', 'otp_attempts', 'otp_verified', 'created_at', 'updated_at')
