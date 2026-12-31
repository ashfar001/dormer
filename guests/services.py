import datetime
import itertools
import random

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from audit.utils import log_action
from bookings.models import Booking
from properties.availability import assert_beds_free, lock_beds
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


# Row locks below use select_for_update(of=('self',)) wherever a nullable
# relation (session.guest, stay.bed) is select_related: Postgres refuses
# FOR UPDATE on the nullable side of an outer join, which SQLite (local dev
# and the test suite) silently ignores.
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
    extra_bed_ids=None,
    amount_paid=None,
    payment_method=None,
):
    session = GuestCheckinSession.objects.select_for_update(of=('self',)).select_related('guest', 'property').get(pk=session.pk)
    if session.status not in [GuestCheckinSession.Status.ID_UPLOADED, GuestCheckinSession.Status.PENDING_RECEPTION]:
        raise ValidationError('This check-in is not ready for approval.')
    if session.is_expired:
        session.expire()
        raise ValidationError('This check-in session has expired.')

    lock_beds([bed_id, *(extra_bed_ids or [])])
    bed = Bed.objects.select_for_update(of=('self',)).select_related('room').get(pk=bed_id)
    if bed.room.property_id != session.property_id:
        raise ValidationError('Selected bed does not belong to this property.')
    if bed.status != Bed.Status.AVAILABLE:
        raise ValidationError('Selected bed is no longer available.')
    if not session.guest:
        raise ValidationError('Guest details are missing for this check-in.')
    if not bed.room.allows_guest_gender(session.guest.gender):
        raise ValidationError('Guest gender is not allowed in the selected dorm.')
    if session.guest.requires_c_form:
        is_complete, missing_fields = validate_c_form_completeness(session)
        if not is_complete:
            raise ValidationError(f'Foreign guest travel details incomplete: {", ".join(missing_fields)}.')

    stay = getattr(session, 'stay', None)
    if not stay:
        raise ValidationError('Stay details are missing. Ask the guest to complete the QR details form before approval.')

    extra_bed_ids = list(dict.fromkeys(extra_bed_ids or []))
    if bed_id in extra_bed_ids:
        raise ValidationError('The primary bed cannot also be selected as an additional bed.')
    extra_beds = list(Bed.objects.select_for_update(of=('self',)).select_related('room').filter(pk__in=extra_bed_ids))
    if len(extra_beds) != len(extra_bed_ids):
        raise ValidationError('One of the selected additional beds no longer exists.')
    for extra_bed in extra_beds:
        if extra_bed.room.property_id != session.property_id:
            raise ValidationError('One of the selected additional beds does not belong to this property.')
        if extra_bed.status != Bed.Status.AVAILABLE:
            raise ValidationError(f'Bed {extra_bed.room.name} / {extra_bed.label} is no longer available.')
        if not extra_bed.room.allows_guest_gender(session.guest.gender):
            raise ValidationError(f'Guest gender is not allowed in {extra_bed.room.name} / {extra_bed.label}.')
    total_beds = 1 + len(extra_beds)
    if stay.guest_count and total_beds != stay.guest_count:
        raise ValidationError(
            f'This stay is for {stay.guest_count} guest(s) but {total_beds} bed(s) were selected.'
        )
    start = max(stay.check_in_date, timezone.localdate())
    assert_beds_free(
        [bed, *extra_beds], start, max(stay.checkout_date, start + datetime.timedelta(days=1)),
        exclude_booking=stay.booking, exclude_stay=stay,
    )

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

    if extra_beds:
        Bed.objects.filter(pk__in=[extra_bed.pk for extra_bed in extra_beds]).update(
            status=Bed.Status.OCCUPIED, reserved_by_session=None, locked_until=None,
        )
    stay.extra_beds.set(extra_beds)

    _record_checkin_payment(stay, payment_status, amount_paid, payment_method, receptionist)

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

    log_action(request, 'checkin.approved', obj=stay, property=session.property, metadata={
        'bed_id': bed.id,
        'extra_bed_ids': [extra_bed.pk for extra_bed in extra_beds],
    })
    return stay


def _record_checkin_payment(stay, payment_status, amount_paid, payment_method, receptionist):
    """Turn "Paid" / "Partial" chosen at approval into real money on the stay.

    Previously the status was only a label: the stay said Paid while its bill
    (which is built from actual Payment rows) still showed the full amount
    due. Now a Payment is recorded, and the stay's payment status is derived
    from what was actually collected, so the label and the balance agree.
    """
    from finance.models import Payment

    if payment_status not in (GuestStay.PaymentStatus.PAID, GuestStay.PaymentStatus.PARTIAL):
        return
    if amount_paid is None and payment_status == GuestStay.PaymentStatus.PAID:
        # "Paid" with no amount typed means the full room charge.
        amount_paid = stay.room_charge_total
        if amount_paid is None:
            raise ValidationError('Enter the room price (or the amount paid) to mark this stay as paid.')
    if not amount_paid or amount_paid <= 0:
        if payment_status == GuestStay.PaymentStatus.PARTIAL:
            raise ValidationError('Enter the amount the guest paid for a partial payment.')
        return  # a free stay can be "paid" without any money changing hands

    payment = Payment(
        property=stay.property,
        guest=stay.guest,
        stay=stay,
        amount=amount_paid,
        method=payment_method or Payment.Method.CASH,
        status=Payment.Status.COLLECTED,
        reference='Collected at check-in',
        collected_by=receptionist,
    )
    payment.full_clean()
    payment.save()

    _grand_total, already_paid, balance = compute_stay_balance(stay)
    stay.payment_status = GuestStay.PaymentStatus.PAID if balance <= 0 else GuestStay.PaymentStatus.PARTIAL
    stay.save(update_fields=['payment_status'])


@transaction.atomic
def take_stay_payment(stay, amount, method, collected_by, reference='', request=None):
    """Money handed over at the desk while the guest is still staying."""
    from finance.models import Payment

    stay = GuestStay.objects.select_for_update(of=('self',)).select_related('guest', 'property').get(pk=stay.pk)
    if stay.status not in GuestStay.COUNTED_STATUSES:
        raise ValidationError('This stay has not been checked in.')
    payment = Payment(
        property=stay.property, guest=stay.guest, stay=stay, amount=amount, method=method,
        status=Payment.Status.COLLECTED, reference=reference, collected_by=collected_by,
    )
    payment.full_clean()
    payment.save()
    refresh_payment_status(stay)
    log_action(request, 'finance.payment_collected', obj=payment, property=stay.property, metadata={'stay_id': stay.pk})
    return payment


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

    stay = GuestStay.objects.select_for_update(of=('self',)).select_related('bed').filter(session=session).first()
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
    from inventory.models import GuestPurchase

    from .billing import build_folio

    # The same folio the bill on screen is drawn from, so the two can't disagree.
    # Once the guest has left, bills settled at checkout are part of what the
    # checkout payment covered, so the whole statement counts.
    in_house = stay.status != GuestStay.Status.CHECKED_OUT
    folio = build_folio(stay, purchase_statuses=[GuestPurchase.PaymentStatus.PENDING] if in_house else None)
    already_paid = folio['amount_paid']
    return folio['grand_total'], already_paid, folio['grand_total'] - already_paid - extra_amount_paid


def refresh_payment_status(stay):
    """Make the Paid / Partial / Unpaid label match the money actually taken.

    Call after anything that changes what a stay owes or has paid.
    """
    if stay.status not in (GuestStay.Status.APPROVED, GuestStay.Status.CHECKED_OUT):
        return stay
    grand_total, paid, balance = compute_stay_balance(stay)
    if stay.room_price is None:
        # The price is still to come (OTA), so it can't be fully paid yet.
        status = GuestStay.PaymentStatus.PARTIAL if paid > 0 else GuestStay.PaymentStatus.UNPAID
    elif balance <= 0:
        status = GuestStay.PaymentStatus.PAID
    else:
        status = GuestStay.PaymentStatus.PARTIAL if paid > 0 else GuestStay.PaymentStatus.UNPAID
    if status != stay.payment_status:
        stay.payment_status = status
        stay.save(update_fields=['payment_status'])
    return stay


@transaction.atomic
def checkout_stay(stay, receptionist, cleaned_data, request=None):
    from finance.models import Payment
    from inventory.models import GuestPurchase

    stay = GuestStay.objects.select_for_update(of=('self',)).select_related('bed', 'property', 'guest').get(pk=stay.pk)
    if stay.status != GuestStay.Status.APPROVED:
        raise ValidationError('Only active stays can be checked out.')

    room_price = cleaned_data.get('room_price')
    if room_price is not None:
        stay.room_price = room_price
    elif stay.room_price is None:
        raise ValidationError('Room price is required for checkout.')

    now = timezone.now()
    actual_checkout_date = timezone.localdate(now)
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

    # The payment saved above is already part of what has been paid.
    _grand_total, total_paid, balance = compute_stay_balance(stay)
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

    bed_status = cleaned_data.get('bed_status', Bed.Status.CLEANING)
    bed = None
    if stay.bed_id:
        bed = Bed.objects.select_for_update().get(pk=stay.bed_id)
        bed.status = bed_status
        bed.save(update_fields=['status'])

    extra_bed_ids = list(stay.extra_beds.values_list('pk', flat=True))
    if extra_bed_ids:
        Bed.objects.select_for_update().filter(pk__in=extra_bed_ids).update(status=bed_status)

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
        'extra_bed_ids': extra_bed_ids,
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
    beds = lock_beds([bed.pk for bed in stay.all_beds])
    assert_beds_free(
        beds, stay.checkout_date, new_checkout_date,
        exclude_booking=stay.booking, exclude_stay=stay, ignore_status=True,
    )

    previous_date = stay.checkout_date
    stay.checkout_date = new_checkout_date
    stay.save(update_fields=['checkout_date'])
    log_action(request, 'stay.extended', obj=stay, property=stay.property, metadata={
        'from_date': str(previous_date),
        'to_date': str(new_checkout_date),
    })
    return refresh_payment_status(stay)  # more nights, more to pay


@transaction.atomic
def change_room(stay, to_bed_id, changed_by, reason='', request=None, extra_to_bed_ids=None):
    """Move a stay to a new bed — or, for a multi-guest party, to a whole new
    set of beds in one go. ``to_bed_id`` is the new primary bed;
    ``extra_to_bed_ids`` (if given) are the rest of the party's new beds.
    The number of new beds must match how many beds the stay currently
    holds (1 + however many extra_beds it has), so a party is always moved
    together rather than left split across old and new beds.
    """
    stay = GuestStay.objects.select_for_update(of=('self',)).select_related('bed', 'property', 'guest').get(pk=stay.pk)
    if stay.status != GuestStay.Status.APPROVED:
        raise ValidationError('Only active stays can be moved.')

    extra_to_bed_ids = list(dict.fromkeys(extra_to_bed_ids or []))
    if to_bed_id in extra_to_bed_ids:
        raise ValidationError('The same bed was selected twice.')

    lock_beds([to_bed_id, *extra_to_bed_ids])
    to_bed = Bed.objects.select_for_update(of=('self',)).select_related('room').get(pk=to_bed_id)
    extra_to_beds = list(Bed.objects.select_for_update(of=('self',)).select_related('room').filter(pk__in=extra_to_bed_ids))
    if len(extra_to_beds) != len(extra_to_bed_ids):
        raise ValidationError('One of the selected beds no longer exists.')

    new_beds = [to_bed] + extra_to_beds
    for bed in new_beds:
        if bed.room.property_id != stay.property_id:
            raise ValidationError('Target bed belongs to another property.')
        if bed.status != Bed.Status.AVAILABLE:
            raise ValidationError(f'Bed {bed.room.name} / {bed.label} is not available.')
        if not bed.room.allows_guest_gender(stay.guest.gender):
            raise ValidationError('Guest gender is not allowed in the target dorm.')
    start = max(stay.check_in_date, timezone.localdate())
    assert_beds_free(
        new_beds, start, max(stay.checkout_date, start + datetime.timedelta(days=1)),
        exclude_booking=stay.booking, exclude_stay=stay,
    )

    old_extra_beds = list(stay.extra_beds.select_for_update())
    old_primary = None
    if stay.bed_id:
        old_primary = Bed.objects.select_for_update().get(pk=stay.bed_id)
    old_beds = ([old_primary] if old_primary else []) + old_extra_beds

    required = len(old_beds) or 1
    if len(new_beds) != required:
        raise ValidationError(
            f'This stay currently has {required} bed{"s" if required != 1 else ""} — select '
            f'{required} new bed{"s" if required != 1 else ""} to move to (selected {len(new_beds)}).'
        )

    for bed in old_beds:
        bed.status = Bed.Status.CLEANING
        bed.save(update_fields=['status'])

    Bed.objects.filter(pk__in=[bed.pk for bed in new_beds]).update(status=Bed.Status.OCCUPIED)

    stay.bed = to_bed
    stay.save(update_fields=['bed'])
    stay.extra_beds.set(extra_to_beds)

    changes = [
        RoomChange.objects.create(stay=stay, from_bed=old_bed, to_bed=new_bed, reason=reason, changed_by=changed_by)
        for old_bed, new_bed in itertools.zip_longest(old_beds, new_beds)
    ]
    log_action(request, 'stay.room_changed', obj=stay, property=stay.property, metadata={
        'from_bed_ids': [bed.pk for bed in old_beds],
        'to_bed_ids': [bed.pk for bed in new_beds],
    })
    return changes
