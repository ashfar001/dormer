import random

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from audit.utils import log_action
from bookings.models import Booking
from properties.models import Bed

from .c_form import validate_c_form_completeness
from .models import GuestCheckinSession, GuestStay, RoomChange


def release_expired_bed_locks(property_obj=None):
    """Free any bed whose temporary reservation hold has lapsed.

    A bed can be soft-locked to a session while a guest is mid check-in;
    if that session never resolves the lock should not hold the bed
    hostage forever. Cheap enough to call from any bed-picker query path,
    not just the periodic expire_checkins sweep.
    """
    queryset = Bed.objects.filter(status=Bed.Status.RESERVED, locked_until__lt=timezone.now())
    if property_obj is not None:
        queryset = queryset.filter(room__property=property_obj)
    return queryset.update(status=Bed.Status.AVAILABLE, reserved_by_session=None, locked_until=None)


def expire_pending_sessions():
    expired = list(GuestCheckinSession.objects.expired())
    for session in expired:
        session.expire()
        Bed.objects.filter(reserved_by_session=session).update(
            status=Bed.Status.AVAILABLE,
            reserved_by_session=None,
            locked_until=None,
        )
    release_expired_bed_locks()
    return len(expired)


def throttled_expire_pending_sessions():
    """Run expire_pending_sessions() at most once per minute.

    This sweep is triggered from several read paths (the public QR entry
    point, the reception dashboard, and its 30s status poll) — without a
    lock it re-scans and per-row-saves every expired session on every
    single hit across all of them.
    """
    if cache.add('guests:expire_sweep_lock', 1, timeout=60):
        return expire_pending_sessions()
    return 0


@transaction.atomic
def approve_checkin(
    session,
    bed_id,
    receptionist,
    notes='',
    request=None,
    payment_status=GuestStay.PaymentStatus.UNPAID,
    booking_source=None,
    booking_source_other='',
    room_price=None,
):
    session = GuestCheckinSession.objects.select_for_update().select_related('guest', 'property').get(pk=session.pk)
    if session.status not in [GuestCheckinSession.Status.ID_UPLOADED, GuestCheckinSession.Status.PENDING_RECEPTION]:
        raise ValidationError('This check-in is not ready for approval.')
    if session.is_expired:
        session.expire()
        raise ValidationError('This check-in session has expired.')

    bed = Bed.objects.select_for_update().select_related('room').get(pk=bed_id)
    if bed.room.property_id != session.property_id:
        raise ValidationError('Selected bed does not belong to this property.')
    if bed.status != Bed.Status.AVAILABLE:
        raise ValidationError('Selected bed is no longer available.')
    if not session.guest:
        raise ValidationError('Guest details are missing for this check-in.')
    if not session.documents.exists():
        raise ValidationError('ID proof is required before approval.')
    if not session.live_photos.exists():
        raise ValidationError('Reception live photo is required before approval.')
    if not bed.room.allows_guest_gender(session.guest.gender):
        raise ValidationError('Guest gender is not allowed in the selected dorm.')
    if session.guest.requires_c_form:
        is_complete, missing_fields = validate_c_form_completeness(session)
        if not is_complete:
            raise ValidationError(f'Foreign guest travel details incomplete: {", ".join(missing_fields)}.')

    stay = getattr(session, 'stay', None)
    if not stay:
        raise ValidationError('Stay details are missing. Ask the guest to complete the QR details form before approval.')
    stay.bed = bed
    selected_source = booking_source or session.booking_source
    selected_other = booking_source_other if booking_source_other is not None else session.booking_source_other
    selected_price = room_price if room_price is not None else session.room_price
    session.booking_source = selected_source
    session.booking_source_other = selected_other or ''
    session.room_price = selected_price
    stay.booking_source = selected_source
    stay.booking_source_other = selected_other or ''
    stay.room_price = selected_price
    stay.status = GuestStay.Status.APPROVED
    stay.payment_status = payment_status
    stay.receptionist = receptionist
    stay.approved_at = timezone.now()
    stay.notes = notes
    stay.full_clean()
    stay.save()
    if stay.booking_id:
        stay.booking.status = Booking.Status.CHECKED_IN
        stay.booking.save(update_fields=['status'])

    bed.status = Bed.Status.OCCUPIED
    bed.reserved_by_session = None
    bed.locked_until = None
    bed.save(update_fields=['status', 'reserved_by_session', 'locked_until'])

    session.status = GuestCheckinSession.Status.APPROVED
    session.verification_status = 'Approved and checked in'
    session.save(update_fields=[
        'status',
        'verification_status',
        'booking_source',
        'booking_source_other',
        'room_price',
        'updated_at',
    ])

    log_action(request, 'checkin.approved', obj=stay, property=session.property, metadata={'bed_id': bed.id})
    return stay


REJECTABLE_STATUSES = [
    GuestCheckinSession.Status.STARTED,
    GuestCheckinSession.Status.OTP_VERIFIED,
    GuestCheckinSession.Status.DETAILS_SUBMITTED,
    GuestCheckinSession.Status.ID_UPLOADED,
    GuestCheckinSession.Status.PENDING_RECEPTION,
]


@transaction.atomic
def reject_checkin(session, receptionist, notes='', request=None):
    session = GuestCheckinSession.objects.select_for_update().select_related('property').get(pk=session.pk)
    if session.status not in REJECTABLE_STATUSES:
        raise ValidationError('This check-in has already been decided and cannot be rejected.')

    session.status = GuestCheckinSession.Status.REJECTED
    session.verification_status = 'Rejected by reception'
    session.save(update_fields=['status', 'verification_status', 'updated_at'])

    stay = GuestStay.objects.select_for_update().select_related('bed').filter(session=session).first()
    if stay:
        bed = stay.bed
        stay.status = GuestStay.Status.REJECTED
        stay.receptionist = receptionist
        stay.rejected_at = timezone.now()
        stay.notes = notes
        stay.bed = None
        stay.save(update_fields=['status', 'receptionist', 'rejected_at', 'notes', 'bed'])
        if bed is not None:
            Bed.objects.filter(pk=bed.pk).update(
                status=Bed.Status.AVAILABLE,
                reserved_by_session=None,
                locked_until=None,
            )

    Bed.objects.filter(reserved_by_session=session).update(
        status=Bed.Status.AVAILABLE,
        reserved_by_session=None,
        locked_until=None,
    )
    log_action(request, 'checkin.rejected', obj=session, property=session.property, metadata={'notes': notes})
    return session


def compute_stay_balance(stay, extra_amount_paid=0):
    """Return (grand_total, already_paid, balance) for *stay* right now.

    ``grand_total`` includes the room charge (at the stay's current
    ``room_price`` and actual nights) plus any of the guest's inventory
    purchases still billed to the room. ``already_paid`` is what's been
    collected against this stay so far; pass ``extra_amount_paid`` to
    preview the balance after a not-yet-saved payment.
    """
    from finance.models import Payment
    from inventory.models import GuestPurchase

    room_total = stay.room_charge_total or 0
    pending_purchase_total = GuestPurchase.objects.filter(
        guest=stay.guest,
        payment_status=GuestPurchase.PaymentStatus.PENDING,
    ).aggregate(total=Sum('total'))['total'] or 0
    subtotal = room_total + pending_purchase_total

    # Same verified-redemption lookup guests/billing.py::build_folio uses —
    # without this, a guest who pays exactly the discounted amount shown on
    # the checkout screen would come out "Partial" here, since this
    # function (not build_folio) is what checkout_stay() actually uses to
    # decide payment_status.
    from loyalty.services import apply_discount_to_subtotal

    _redemption, _discount_amount, grand_total = apply_discount_to_subtotal(subtotal, stay)

    already_paid = stay.payments.filter(status=Payment.Status.COLLECTED).aggregate(total=Sum('amount'))['total'] or 0
    balance = grand_total - already_paid - extra_amount_paid
    return grand_total, already_paid, balance


@transaction.atomic
def checkout_stay(stay, receptionist, cleaned_data, request=None):
    from finance.models import Payment
    from inventory.models import GuestPurchase

    stay = GuestStay.objects.select_for_update().select_related('bed', 'property', 'guest').get(pk=stay.pk)
    if stay.status != GuestStay.Status.APPROVED:
        raise ValidationError('Only active stays can be checked out.')

    room_price = cleaned_data.get('room_price')
    if room_price is not None:
        stay.room_price = room_price
    elif stay.room_price is None:
        raise ValidationError('Room price is required for checkout.')

    now = timezone.now()
    actual_checkout_date = now.date()
    # Early checkout or an overstay both mean the planned checkout_date no
    # longer reflects reality — bill for nights actually stayed.
    if actual_checkout_date != stay.checkout_date:
        stay.checkout_date = actual_checkout_date

    amount_paid = cleaned_data.get('amount_paid') or 0
    payment_method = cleaned_data.get('payment_method')

    payment = None
    if amount_paid > 0:
        if not payment_method:
            raise ValidationError('Payment method is required when an amount is paid.')
        payment = Payment(
            property=stay.property,
            guest=stay.guest,
            stay=stay,
            amount=amount_paid,
            method=payment_method,
            status=Payment.Status.COLLECTED,
            reference=cleaned_data.get('reference', ''),
            collected_by=receptionist,
        )
        payment.full_clean()
        payment.save()

    grand_total, already_paid_before, _ = compute_stay_balance(stay)
    total_paid = already_paid_before + amount_paid
    balance = grand_total - total_paid
    if balance <= 0:
        stay.payment_status = GuestStay.PaymentStatus.PAID
        # Settle any room-bill purchases now that the guest has paid in full.
        GuestPurchase.objects.filter(
            guest=stay.guest, payment_status=GuestPurchase.PaymentStatus.PENDING,
        ).update(payment_status=GuestPurchase.PaymentStatus.COLLECTED, payment=payment)
    elif total_paid > 0:
        stay.payment_status = GuestStay.PaymentStatus.PARTIAL
    else:
        stay.payment_status = GuestStay.PaymentStatus.UNPAID

    bed = None
    if stay.bed_id:
        bed = Bed.objects.select_for_update().get(pk=stay.bed_id)
        bed.status = cleaned_data.get('bed_status', Bed.Status.CLEANING)
        bed.save(update_fields=['status'])

    stay.status = GuestStay.Status.CHECKED_OUT
    stay.checked_out_at = now
    stay.checkout_by = receptionist
    notes = cleaned_data.get('notes', '')
    if notes:
        stay.notes = f'{stay.notes}\nCheckout: {notes}'.strip()

    stay.save(update_fields=['room_price', 'checkout_date', 'payment_status', 'status', 'checked_out_at', 'checkout_by', 'notes'])

    if stay.booking_id:
        stay.booking.status = Booking.Status.CHECKED_OUT
        stay.booking.save(update_fields=['status'])

    log_action(request, 'stay.checked_out', obj=stay, property=stay.property, metadata={
        'bed_status': bed.status if bed else None,
        'bed_id': bed.pk if bed else None,
        'amount_paid': str(amount_paid),
        'payment_status': stay.payment_status,
        'balance_due': str(max(balance, 0)),
    })
    return stay


@transaction.atomic
def extend_stay(stay, new_checkout_date, changed_by, request=None):
    """Push out a stay's planned checkout date (guest requests more nights)."""
    stay = GuestStay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != GuestStay.Status.APPROVED:
        raise ValidationError('Only active stays can be extended.')
    if new_checkout_date <= stay.checkout_date:
        raise ValidationError('New checkout date must be after the current checkout date.')

    previous_date = stay.checkout_date
    stay.checkout_date = new_checkout_date
    stay.save(update_fields=['checkout_date'])
    log_action(request, 'stay.extended', obj=stay, property=stay.property, metadata={
        'from_date': str(previous_date),
        'to_date': str(new_checkout_date),
    })
    return stay


@transaction.atomic
def change_room(stay, to_bed_id, changed_by, reason='', request=None):
    stay = GuestStay.objects.select_for_update().select_related('bed', 'property', 'guest').get(pk=stay.pk)
    if stay.status != GuestStay.Status.APPROVED:
        raise ValidationError('Only active stays can be moved.')

    to_bed = Bed.objects.select_for_update().select_related('room').get(pk=to_bed_id)
    if to_bed.status != Bed.Status.AVAILABLE:
        raise ValidationError('Target bed is not available.')
    if to_bed.room.property_id != stay.property_id:
        raise ValidationError('Target bed belongs to another property.')
    if not to_bed.room.allows_guest_gender(stay.guest.gender):
        raise ValidationError('Guest gender is not allowed in the target dorm.')

    from_bed = stay.bed
    if from_bed:
        from_bed = Bed.objects.select_for_update().get(pk=from_bed.pk)
        from_bed.status = Bed.Status.CLEANING
        from_bed.save(update_fields=['status'])

    to_bed.status = Bed.Status.OCCUPIED
    to_bed.save(update_fields=['status'])
    stay.bed = to_bed
    stay.save(update_fields=['bed'])
    change = RoomChange.objects.create(stay=stay, from_bed=from_bed, to_bed=to_bed, reason=reason, changed_by=changed_by)
    log_action(request, 'stay.room_changed', obj=stay, property=stay.property, metadata={'from_bed_id': from_bed.pk if from_bed else None, 'to_bed_id': to_bed.pk})
    return change
