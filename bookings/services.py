from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from audit.utils import log_action
from properties.availability import assert_beds_free, lock_beds

from .models import Booking

BOOKING_SOURCE_MAP = {
    Booking.BookingType.WALK_IN: 'walk_in',
    Booking.BookingType.BOOKING_COM: 'booking_com',
}


@transaction.atomic
def assign_beds(booking, bed_ids, staff, request=None):
    """Hold exactly these beds for the booking's dates (or none at all).

    The bed rows are locked before checking, so when two people book the same
    bed at once the second one is refused instead of double-booking it.
    """
    bed_ids = list(dict.fromkeys(int(bed_id) for bed_id in bed_ids))
    # Re-read under a lock: the booking may have been cancelled meanwhile.
    current = Booking.objects.select_for_update(of=('self',)).get(pk=booking.pk)
    if current.status != Booking.Status.RESERVED:
        raise ValidationError('Beds can only be changed on a reserved booking.')
    if bed_ids and len(bed_ids) != booking.guest_count:
        raise ValidationError(
            f'This booking is for {booking.guest_count} guest(s) but {len(bed_ids)} bed(s) were selected.'
        )
    beds = lock_beds(bed_ids)
    if len(beds) != len(bed_ids):
        raise ValidationError('One of the selected beds no longer exists.')
    for bed in beds:
        if bed.room.property_id != booking.property_id or not bed.room.is_active:
            raise ValidationError(f'Bed {bed.room.name} / {bed.label} does not belong to this property.')
        if booking.guest and not bed.room.allows_guest_gender(booking.guest.gender):
            raise ValidationError(
                f'{bed.room.name} is a {bed.room.get_dorm_gender_display().lower()} dorm, '
                f'so {booking.guest.name} cannot be placed there.'
            )
    assert_beds_free(beds, booking.check_in_date, booking.checkout_date, exclude_booking=booking)

    booking.beds.set(beds)
    if beds:
        first = next(bed for bed in beds if bed.pk == bed_ids[0])
        booking.room = first.room
        booking.save(update_fields=['room'])
    log_action(request, 'booking.beds_assigned', obj=booking, property=booking.property,
               metadata={'bed_ids': bed_ids})
    return booking


@transaction.atomic
def move_booking(booking, bed_ids, check_in, checkout, staff, request=None):
    """New beds and/or new dates for a reserved booking, in one step."""
    from guests.models import GuestCheckinSession

    booking = Booking.objects.select_for_update(of=('self',)).select_related('property', 'guest').get(pk=booking.pk)
    if checkout <= check_in:
        raise ValidationError('Checkout date must be after the check-in date.')
    if (check_in, checkout) != (booking.check_in_date, booking.checkout_date):
        if check_in != booking.check_in_date and check_in < timezone.localdate():
            raise ValidationError('A booking cannot be moved into the past.')
        if GuestCheckinSession.objects.filter(booking=booking).pending().exists():
            raise ValidationError('Check-in has already started for this booking. Finish it in Reception first.')
        old = (booking.check_in_date, booking.checkout_date)
        booking.check_in_date, booking.checkout_date = check_in, checkout
        booking.save(update_fields=['check_in_date', 'checkout_date'])
        log_action(request, 'booking.dates_changed', obj=booking, property=booking.property,
                   metadata={'from': [str(day) for day in old], 'to': [str(check_in), str(checkout)]})
    return assign_beds(booking, bed_ids, staff, request)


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
