from django.core.exceptions import ValidationError
from django.db import transaction

from audit.utils import log_action

from .models import Booking

BOOKING_SOURCE_MAP = {
    Booking.BookingType.WALK_IN: 'walk_in',
    Booking.BookingType.BOOKING_COM: 'booking_com',
}


@transaction.atomic
def start_checkin_from_booking(booking, staff, request=None):
    """Create (or resume) the guest check-in pipeline for a reserved booking.

    Reuses the existing QR/OTP check-in state machine — the session is
    marked OTP-verified since a staff member is initiating it at the desk
    from a confirmed reservation, and reception finishes the flow with the
    normal ID upload + approval steps.
    """
    from guests.models import GuestCheckinSession, GuestStay

    if not booking.guest:
        raise ValidationError('Add a guest to this booking before starting check-in.')
    if booking.status != Booking.Status.RESERVED:
        raise ValidationError('Only reserved bookings can start check-in.')

    existing_session = GuestCheckinSession.objects.filter(booking=booking).pending().first()
    if existing_session:
        return existing_session

    booking_source = BOOKING_SOURCE_MAP.get(booking.booking_type, 'other')
    session = GuestCheckinSession.objects.create(
        mobile_number=booking.guest.mobile_number,
        otp_verified=True,
        property=booking.property,
        guest=booking.guest,
        booking=booking,
        booking_type=booking.booking_type,
        booking_source=booking_source,
        booking_source_other='' if booking_source != 'other' else booking.get_booking_type_display(),
        room_price=booking.price,
        expires_at=GuestCheckinSession.new_expiry(),
        status=GuestCheckinSession.Status.PENDING_RECEPTION,
        progress='id_uploaded',
        verification_status='Started from booking — pending ID verification',
    )
    GuestStay.objects.update_or_create(
        session=session,
        defaults={
            'guest': booking.guest,
            'property': booking.property,
            'booking': booking,
            'check_in_date': booking.check_in_date,
            'checkout_date': booking.checkout_date,
            'guest_count': booking.guest_count,
            'purpose_of_visit': 'Booking check-in',
            'room_price': booking.price,
            'booking_source': booking_source,
        },
    )
    log_action(request, 'booking.checkin_started', obj=booking, property=booking.property)
    return session


@transaction.atomic
def cancel_booking(booking, cancelled_by, reason='', request=None):
    if booking.status not in [Booking.Status.RESERVED]:
        raise ValidationError('Only reserved bookings can be cancelled.')
    booking.status = Booking.Status.CANCELLED
    if reason:
        booking.notes = f'{booking.notes}\nCancelled: {reason}'.strip()
    booking.save(update_fields=['status', 'notes'])
    log_action(request, 'booking.cancelled', obj=booking, property=booking.property, metadata={'reason': reason})
    return booking


@transaction.atomic
def mark_booking_no_show(booking, staff, request=None):
    if booking.status != Booking.Status.RESERVED:
        raise ValidationError('Only reserved bookings can be marked as no-show.')
    booking.status = Booking.Status.NO_SHOW
    booking.save(update_fields=['status'])
    log_action(request, 'booking.no_show', obj=booking, property=booking.property)
    return booking
