import random

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from audit.utils import log_action
from bookings.models import Booking
from properties.models import Bed

from .models import GuestCheckinSession, GuestStay, RoomChange


def generate_otp():
    return f'{random.randint(100000, 999999)}'


def expire_pending_sessions():
    expired = list(GuestCheckinSession.objects.expired())
    for session in expired:
        session.expire()
        Bed.objects.filter(reserved_by_session=session).update(
            status=Bed.Status.AVAILABLE,
            reserved_by_session=None,
            locked_until=None,
        )
    return len(expired)


@transaction.atomic
def approve_checkin(session, bed_id, receptionist, notes='', request=None, payment_status=GuestStay.PaymentStatus.UNPAID):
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

    stay = getattr(session, 'stay', None)
    if not stay:
        raise ValidationError('Stay details are missing. Ask the guest to complete the QR details form before approval.')
    stay.bed = bed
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
    session.save(update_fields=['status', 'verification_status', 'updated_at'])

    log_action(request, 'checkin.approved', obj=stay, property=session.property, metadata={'bed_id': bed.id})
    return stay


def reject_checkin(session, receptionist, notes='', request=None):
    session.status = GuestCheckinSession.Status.REJECTED
    session.verification_status = 'Rejected by reception'
    session.save(update_fields=['status', 'verification_status', 'updated_at'])
    if hasattr(session, 'stay'):
        session.stay.status = GuestStay.Status.REJECTED
        session.stay.receptionist = receptionist
        session.stay.rejected_at = timezone.now()
        session.stay.notes = notes
        session.stay.save(update_fields=['status', 'receptionist', 'rejected_at', 'notes'])
    Bed.objects.filter(reserved_by_session=session).update(
        status=Bed.Status.AVAILABLE,
        reserved_by_session=None,
        locked_until=None,
    )
    log_action(request, 'checkin.rejected', obj=session, property=session.property, metadata={'notes': notes})
    return session


@transaction.atomic
def checkout_stay(stay, receptionist, bed_status, notes='', request=None):
    stay = GuestStay.objects.select_for_update().select_related('bed', 'property', 'guest').get(pk=stay.pk)
    if stay.status != GuestStay.Status.APPROVED:
        raise ValidationError('Only active stays can be checked out.')
    if stay.payment_status not in [GuestStay.PaymentStatus.PAID, GuestStay.PaymentStatus.REFUNDED]:
        raise ValidationError('Payment must be paid or refunded before checkout.')

    bed = None
    if stay.bed_id:
        bed = Bed.objects.select_for_update().get(pk=stay.bed_id)
        bed.status = bed_status
        bed.save(update_fields=['status'])

    stay.status = GuestStay.Status.CHECKED_OUT
    stay.checked_out_at = timezone.now()
    stay.checkout_by = receptionist
    if notes:
        stay.notes = f'{stay.notes}\nCheckout: {notes}'.strip()
    stay.save(update_fields=['status', 'checked_out_at', 'checkout_by', 'notes'])
    if stay.booking_id:
        stay.booking.status = Booking.Status.CHECKED_OUT
        stay.booking.save(update_fields=['status'])
    log_action(request, 'stay.checked_out', obj=stay, property=stay.property, metadata={'bed_status': bed_status, 'bed_id': bed.pk if bed else None})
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
