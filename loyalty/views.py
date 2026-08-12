"""
Reception-facing views for loyalty discount redemption.

No django-htmx is installed anywhere in this codebase, and there is no
existing HTMX usage to match (checked guests/reception_views.py,
inventory/views.py, and every template under guests/templates/reception/ —
the closest existing "AJAX partial" precedent is inventory's POS screen,
which drives itself with plain `fetch()` calls against small JsonResponse/
HTML-returning endpoints; see inventory/templates/inventory/guest_purchase.html).
These views follow that same existing pattern instead: the mutating
endpoints below render small HTML partials that the redemption page's own
JS swaps into a target container via fetch()+innerHTML — no full page
reload on Send OTP / Verify, just without a dependency the rest of the app
doesn't have either.
"""

from decimal import Decimal

from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from audit.utils import log_action
from guests.billing import build_folio
from guests.models import Guest

from . import otp as otp_module
from . import services
from .forms import OtpVerifyForm
from .models import CouponRedemption
from .permissions import loyalty_permission_required


@loyalty_permission_required
def redeem(request, guest_id):
    """The redemption page — guest header, current bill, and the
    eligibility/OTP panel that the partials below get swapped into."""
    guest = get_object_or_404(Guest, pk=guest_id)
    stay = services.current_active_stay(guest, request.active_property)
    tier = None
    ineligible_reason = None
    already_redeemed = None
    folio = None
    if stay:
        already_redeemed = CouponRedemption.objects.filter(
            stay=stay, status=CouponRedemption.Status.VERIFIED,
        ).select_related('tier').first()
        if not already_redeemed:
            eligible, tier, ineligible_reason = services.is_eligible_for_discount(guest, stay)
        folio = build_folio(stay)
    return render(request, 'loyalty/redeem.html', {
        'guest': guest,
        'stay': stay,
        'tier': tier,
        'ineligible_reason': ineligible_reason,
        'already_redeemed': already_redeemed,
        'folio': folio,
    })


@loyalty_permission_required
def check_eligibility(request):
    """GET ?phone=<number> → JSON eligibility, no OTP involved.

    Used by the redemption page's JS to re-confirm eligibility server-side
    right before "Send OTP" is offered — the guest register's badge is a
    point-in-time snapshot from when that list page was rendered and
    shouldn't be trusted for a state-changing action taken moments later.
    """
    phone = request.GET.get('phone', '').strip()
    if not phone:
        return JsonResponse({'error': 'phone is required'}, status=400)

    guest = Guest.objects.filter(mobile_number=phone).order_by('-created_at').first()
    if guest is None:
        return JsonResponse({'eligible': False, 'reason': 'No guest on file for this phone number.'})

    stay = services.current_active_stay(guest, request.active_property)
    if stay is None:
        return JsonResponse({
            'eligible': False, 'guest_id': guest.pk,
            'reason': 'No current stay for this guest at this property.',
        })

    if CouponRedemption.objects.filter(stay=stay, status=CouponRedemption.Status.VERIFIED).exists():
        return JsonResponse({
            'eligible': False, 'guest_id': guest.pk, 'stay_id': stay.pk,
            'reason': 'Already redeemed for this stay.',
        })

    eligible, tier, reason = services.is_eligible_for_discount(guest, stay)
    if not eligible:
        return JsonResponse({'eligible': False, 'guest_id': guest.pk, 'stay_id': stay.pk, 'reason': reason})

    return JsonResponse({
        'eligible': True,
        'guest_id': guest.pk,
        'stay_id': stay.pk,
        'tier': {'id': tier.pk, 'name': tier.name, 'discount_percent': str(tier.discount_percent)},
    })


@loyalty_permission_required
@require_POST
def send_otp(request, guest_id):
    """Sends a fresh OTP to the guest's phone on file. Never returns,
    renders, or logs the code — only that a send happened."""
    guest = get_object_or_404(Guest, pk=guest_id)
    stay = services.current_active_stay(guest, request.active_property)
    if stay is None:
        return render(request, 'loyalty/partials/error.html', {
            'message': 'No current stay found for this guest.',
        })

    try:
        redemption = services.start_redemption(guest, stay, request.user)
    except services.RedemptionError as exc:
        log_action(request, 'loyalty.otp_send_failed', obj=guest, property=stay.property, metadata={'reason': str(exc)})
        return render(request, 'loyalty/partials/error.html', {'message': str(exc)})

    log_action(request, 'loyalty.otp_sent', obj=redemption, property=stay.property, metadata={'tier': redemption.tier.name})
    return render(request, 'loyalty/partials/otp_form.html', {'redemption': redemption, 'guest': guest})


@loyalty_permission_required
@require_POST
def verify_redeem(request, redemption_id):
    """Verifies the OTP the guest read out loud and, on success, applies
    the discount to the stay's bill by marking this redemption VERIFIED —
    guests/billing.py::build_folio picks up any VERIFIED redemption for a
    stay automatically."""
    redemption = get_object_or_404(
        CouponRedemption.objects.select_related('guest', 'stay', 'stay__property', 'tier'),
        pk=redemption_id, stay__property=request.active_property,
    )
    form = OtpVerifyForm(request.POST)
    if not form.is_valid():
        return render(request, 'loyalty/partials/error.html', {
            'message': 'Enter the 6-digit code exactly as the guest reads it out.',
            'redemption': redemption,
        })

    with transaction.atomic():
        redemption = CouponRedemption.objects.select_for_update().get(pk=redemption.pk)
        if CouponRedemption.objects.filter(
            stay=redemption.stay, status=CouponRedemption.Status.VERIFIED,
        ).exclude(pk=redemption.pk).exists():
            log_action(request, 'loyalty.redeem_failed', obj=redemption, property=redemption.stay.property,
                       metadata={'reason': 'already_redeemed'})
            return render(request, 'loyalty/partials/error.html', {
                'message': 'This stay has already redeemed a loyalty discount.',
                'redemption': redemption,
            })

        # Subtotal *before* this redemption is marked VERIFIED — build_folio
        # only applies a VERIFIED redemption's discount, so this is exactly
        # the undiscounted amount the percent below is taken from.
        subtotal_before = build_folio(redemption.stay)['subtotal']
        success, error = otp_module.verify(redemption, form.cleaned_data['otp'], redeemed_by=request.user)
        if success:
            redemption.discount_amount = (subtotal_before * redemption.discount_percent_applied / Decimal('100')).quantize(Decimal('0.01'))
            redemption.save(update_fields=['discount_amount', 'updated_at'])

    if not success:
        log_action(request, 'loyalty.redeem_failed', obj=redemption, property=redemption.stay.property,
                   metadata={'reason': error, 'status': redemption.status})
        return render(request, 'loyalty/partials/error.html', {'message': error, 'redemption': redemption})

    log_action(request, 'loyalty.coupon_redeemed', obj=redemption, property=redemption.stay.property, metadata={
        'tier': redemption.tier.name,
        'discount_percent': str(redemption.discount_percent_applied),
        'discount_amount': str(redemption.discount_amount),
    })
    folio = build_folio(redemption.stay)
    return render(request, 'loyalty/partials/success.html', {
        'redemption': redemption, 'folio': folio, 'reload_to_refresh_bill': True,
    })
