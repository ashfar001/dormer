"""
Super Admin configuration UI for the loyalty program — Settings → Loyalty
& Discounts. Everything a property owner needs to run the program day to
day (tiers, eligible booking sources, redemption history) lives here in
the branded Dormer UI; Django admin is not part of the normal workflow.

Gated with the bare `@role_required()` (admins only — Super Admin and
Property Admin, per accounts/permissions.py's ADMIN_ROLES), matching every
other page under core:settings_*.
"""

from django.contrib import messages
from django.db.models import ProtectedError, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.permissions import role_required
from audit.utils import log_action
from core.pagination import paginate
from guests.models import GuestCheckinSession

from . import services
from .admin_forms import LoyaltyDiscountTierForm, VoidRedemptionForm
from .models import CouponRedemption, LoyaltyBookingSourceRule, LoyaltyDiscountTier


@role_required()
def admin_dashboard(request):
    return render(request, 'loyalty/admin/dashboard.html', services.dashboard_stats())


@role_required()
def admin_tiers(request):
    tiers = paginate(request, LoyaltyDiscountTier.objects.all(), per_page=25)
    return render(request, 'loyalty/admin/tiers.html', {'tiers': tiers})


@role_required()
def admin_tier_form(request, pk=None):
    tier = get_object_or_404(LoyaltyDiscountTier, pk=pk) if pk else None
    form = LoyaltyDiscountTierForm(request.POST or None, instance=tier)
    if request.method == 'POST' and form.is_valid():
        tier = form.save()
        log_action(request, 'loyalty.tier_updated' if pk else 'loyalty.tier_created', obj=tier, metadata={
            'discount_percent': str(tier.discount_percent), 'active': tier.active,
        })
        messages.success(request, f'{tier.name} saved.')
        return redirect('loyalty:admin-tiers')
    return render(request, 'loyalty/admin/tier_form.html', {
        'form': form, 'tier': tier, 'title': f'Edit {tier.name}' if tier else 'Add Loyalty Tier',
    })


@role_required()
@require_POST
def admin_tier_toggle_active(request, pk):
    tier = get_object_or_404(LoyaltyDiscountTier, pk=pk)
    tier.active = not tier.active
    tier.save(update_fields=['active', 'updated_at'])
    log_action(request, 'loyalty.tier_updated', obj=tier, metadata={'active': tier.active})
    messages.success(request, f'{tier.name} is now {"active" if tier.active else "inactive"}.')
    return redirect('loyalty:admin-tiers')


@role_required()
@require_POST
def admin_tier_delete(request, pk):
    tier = get_object_or_404(LoyaltyDiscountTier, pk=pk)
    try:
        tier.delete()
    except ProtectedError:
        messages.error(request, f'{tier.name} has redemption history and cannot be deleted — deactivate it instead.')
        return redirect('loyalty:admin-tiers')
    log_action(request, 'loyalty.tier_deleted', obj=tier)
    messages.success(request, f'{tier.name} deleted.')
    return redirect('loyalty:admin-tiers')


@role_required()
def admin_sources(request):
    # Backfill any BookingSource choice added since the last seed — keeps
    # the toggle list complete without needing a fresh migration.
    existing = set(LoyaltyBookingSourceRule.objects.values_list('booking_source', flat=True))
    missing = [choice for choice, _label in GuestCheckinSession.BookingSource.choices if choice not in existing]
    if missing:
        LoyaltyBookingSourceRule.objects.bulk_create([
            LoyaltyBookingSourceRule(booking_source=choice) for choice in missing
        ])
    rules = LoyaltyBookingSourceRule.objects.all()
    return render(request, 'loyalty/admin/sources.html', {'rules': rules})


@role_required()
@require_POST
def admin_source_toggle(request, pk):
    rule = get_object_or_404(LoyaltyBookingSourceRule, pk=pk)
    rule.enabled = not rule.enabled
    rule.save(update_fields=['enabled', 'updated_at'])
    log_action(request, 'loyalty.source_rule_updated', obj=rule, metadata={
        'booking_source': rule.booking_source, 'enabled': rule.enabled,
    })
    messages.success(request, f'{rule.get_booking_source_display()} is now {"enabled" if rule.enabled else "disabled"} for loyalty discounts.')
    return redirect('loyalty:admin-sources')


@role_required()
def admin_redemptions(request):
    redemptions = CouponRedemption.objects.select_related('guest', 'stay', 'stay__property', 'tier', 'redeemed_by')
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', '')
    if query:
        redemptions = redemptions.filter(Q(guest__name__icontains=query) | Q(guest__mobile_number__icontains=query))
    if status_filter:
        redemptions = redemptions.filter(status=status_filter)
    return render(request, 'loyalty/admin/redemptions.html', {
        'redemptions': paginate(request, redemptions, per_page=30),
        'query': query,
        'status_filter': status_filter,
        'status_choices': CouponRedemption.Status.choices,
    })


@role_required()
@require_POST
def admin_redemption_void(request, pk):
    redemption = get_object_or_404(CouponRedemption.objects.select_related('stay', 'stay__property'), pk=pk)
    form = VoidRedemptionForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'A reason is required to void a redemption.')
        return redirect('loyalty:admin-redemptions')
    try:
        services.void_redemption(redemption, request.user, form.cleaned_data['reason'])
    except services.RedemptionError as exc:
        messages.error(request, str(exc))
        return redirect('loyalty:admin-redemptions')
    log_action(request, 'loyalty.redemption_voided', obj=redemption, property=redemption.stay.property, metadata={
        'reason': form.cleaned_data['reason'],
    })
    messages.success(request, 'Redemption voided — the stay can be redeemed again if still eligible.')
    return redirect('loyalty:admin-redemptions')
