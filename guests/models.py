import uuid
from datetime import timedelta
from builtins import property as property_decorator

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone


from .countries import EXEMPT_NATIONALITIES
from .storage import get_private_storage


# No 0/O or 1/I/L, so a ticket read out at the desk can't be mistyped.
TICKET_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
TICKET_LENGTH = 6


def generate_ticket_code():
    import secrets
    return ''.join(secrets.choice(TICKET_ALPHABET) for _ in range(TICKET_LENGTH))


def normalize_ticket_query(query):
    """'#k7q-4mz' → 'K7Q4MZ' — how staff type a ticket vs how it's stored."""
    return ''.join(ch for ch in query.upper() if ch.isalnum())


def ticket_q(query, prefix=''):
    """Q matching a (possibly partial, loosely typed) guest ticket code."""
    from django.db.models import Q
    code = normalize_ticket_query(query)
    if not code:
        return Q(pk__in=[])
    return Q(**{f'{prefix}ticket_code__icontains': code})


def private_upload_path(instance, filename):
    return f'guest_uploads/{instance.property_id or "unassigned"}/{uuid.uuid4()}_{filename}'


class Guest(models.Model):
    class Gender(models.TextChoices):
        MALE = 'male', 'Male'
        FEMALE = 'female', 'Female'
        OTHER = 'other', 'Other'

    name = models.CharField(max_length=140)
    mobile_number = models.CharField(max_length=20, db_index=True)
    # Optional. International guests may give this instead of a mobile number (see GuestDetailsForm.clean).
    email = models.EmailField(blank=True)
    address = models.TextField()
    nationality = models.CharField(max_length=80)
    gender = models.CharField(max_length=12, choices=Gender.choices, default=Gender.MALE)
    id_type = models.CharField(max_length=60)
    id_number = models.CharField(max_length=80, db_index=True)
    last_id_uploaded_at = models.DateTimeField(null=True, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    is_foreign_national = models.BooleanField(default=False)
    # Short code the guest can quote at the desk/POS instead of their name.
    ticket_code = models.CharField(max_length=12, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.mobile_number})'

    def save(self, *args, **kwargs):
        if not self.ticket_code:
            code = generate_ticket_code()
            while Guest.objects.filter(ticket_code=code).exists():
                code = generate_ticket_code()
            self.ticket_code = code
        super().save(*args, **kwargs)

    @property_decorator
    def requires_c_form(self):
        """Legally FRRO-reportable — foreign national, minus visa-exempt Nepal/Bhutan."""
        return self.is_foreign_national and self.nationality not in EXEMPT_NATIONALITIES


class GuestFlag(models.Model):
    class FlagType(models.TextChoices):
        BLACKLISTED = 'blacklisted', 'Blacklisted'
        SUSPICIOUS = 'suspicious', 'Suspicious'
        PAYMENT_ISSUE = 'payment_issue', 'Payment issue'
        PREVIOUS_INCIDENT = 'previous_incident', 'Previous incident'

    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name='flags')
    flag_type = models.CharField(max_length=32, choices=FlagType.choices)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.guest} - {self.get_flag_type_display()}'


class GuestCheckinSessionQuerySet(models.QuerySet):
    def pending(self):
        return self.filter(status__in=[
            GuestCheckinSession.Status.STARTED,
            GuestCheckinSession.Status.OTP_VERIFIED,
            GuestCheckinSession.Status.DETAILS_SUBMITTED,
            GuestCheckinSession.Status.ID_UPLOADED,
            GuestCheckinSession.Status.PENDING_RECEPTION,
        ])

    def expired(self):
        return self.pending().filter(expires_at__lt=timezone.now())


class GuestCheckinSession(models.Model):
    class BookingSource(models.TextChoices):
        WALK_IN = 'walk_in', 'Walk-in'
        BOOKING_COM = 'booking_com', 'Booking.com'
        AGODA = 'agoda', 'Agoda'
        HOSTELWORLD = 'hostelworld', 'Hostelworld'
        AIRBNB = 'airbnb', 'Airbnb'
        EXPEDIA = 'expedia', 'Expedia'
        GOIBIBO = 'goibibo', 'Goibibo'
        MAKEMYTRIP = 'makemytrip', 'MakeMyTrip'
        OTHER = 'other', 'Other'

    class CheckinSource(models.TextChoices):
        """How this check-in was started — not how the guest booked
        (that's BookingSource/booking_source). A booking.com reservation
        can still be *checked in* over the phone/OTP by the guest (GUEST_QR)
        or keyed in at the desk (RECEPTION_DESK) because the guest's phone,
        OTP delivery, or documents didn't cooperate.
        """
        GUEST_QR = 'guest_qr', 'Guest QR'
        RECEPTION_DESK = 'reception_desk', 'Reception Desk'

    class Status(models.TextChoices):
        STARTED = 'started', 'Started'
        OTP_VERIFIED = 'otp_verified', 'OTP verified'
        DETAILS_SUBMITTED = 'details_submitted', 'Details submitted'
        ID_UPLOADED = 'id_uploaded', 'ID uploaded'
        PENDING_RECEPTION = 'pending_reception', 'Pending reception'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        EXPIRED = 'expired', 'Expired'

    session_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    mobile_number = models.CharField(max_length=20, db_index=True)
    # Stores a SHA-256 hash of the OTP, never the plaintext code. Cleared on
    # successful verification so a code cannot be replayed.
    otp_code = models.CharField(max_length=64, blank=True)
    otp_created_at = models.DateTimeField(null=True, blank=True)
    otp_verified = models.BooleanField(default=False)
    otp_attempts = models.PositiveSmallIntegerField(default=0)
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='checkin_sessions')
    guest = models.ForeignKey(Guest, on_delete=models.SET_NULL, null=True, blank=True, related_name='checkin_sessions')
    booking = models.ForeignKey('bookings.Booking', on_delete=models.SET_NULL, null=True, blank=True, related_name='checkin_sessions')
    checkin_source = models.CharField(max_length=20, choices=CheckinSource.choices, default=CheckinSource.GUEST_QR)
    # Which staff member started this session at the desk — null for
    # guest-initiated QR sessions (there's no staff login on that side).
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.STARTED)
    progress = models.CharField(max_length=80, default='mobile_submitted')
    booking_type = models.CharField(max_length=24, default='walk_in')
    booking_source = models.CharField(max_length=24, choices=BookingSource.choices, default=BookingSource.WALK_IN)
    booking_source_other = models.CharField(max_length=120, blank=True)
    room_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    room_preference = models.CharField(max_length=120, blank=True)
    verification_status = models.CharField(max_length=80, default='Awaiting guest details')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = GuestCheckinSessionQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['property', 'mobile_number', 'status']),
        ]

    def __str__(self):
        return f'{self.mobile_number} / {self.property}'

    @property_decorator
    def booking_source_label(self):
        if self.booking_source == self.BookingSource.OTHER and self.booking_source_other:
            return self.booking_source_other
        return self.get_booking_source_display()

    @property_decorator
    def room_price_label(self):
        if self.room_price is None:
            return 'Pending' if self.booking_source != self.BookingSource.WALK_IN else 'Required'
        return f'₹{self.room_price}'

    @classmethod
    def new_expiry(cls):
        return timezone.now() + timedelta(hours=6)

    @property_decorator
    def is_expired(self):
        return self.expires_at <= timezone.now()

    def verify_otp(self, code):
        """Legacy verify — use otp_service.verify_otp() for new code."""
        from .otp_service import verify_otp as _verify
        success, _error = _verify(self, code)
        return success

    def expire(self):
        self.status = self.Status.EXPIRED
        self.save(update_fields=['status', 'updated_at'])


class GuestStay(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        CHECKED_OUT = 'checked_out', 'Checked-out'

    # Stays that really happened: a check-in still waiting for approval, or one
    # that was turned away, is not an arrival, a departure or a debt.
    COUNTED_STATUSES = (Status.APPROVED, Status.CHECKED_OUT)

    class PaymentStatus(models.TextChoices):
        UNPAID = 'unpaid', 'Unpaid'
        PARTIAL = 'partial', 'Partial'
        PAID = 'paid', 'Paid'
        REFUNDED = 'refunded', 'Refunded'

    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name='stays')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='guest_stays')
    session = models.OneToOneField(GuestCheckinSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='stay')
    booking = models.ForeignKey('bookings.Booking', on_delete=models.SET_NULL, null=True, blank=True, related_name='guest_stays')
    bed = models.ForeignKey('properties.Bed', on_delete=models.SET_NULL, null=True, blank=True, related_name='guest_stays')
    # Beds for the rest of the party beyond `bed` (the primary bed) — a
    # guest_count > 1 check-in needs one bed per person, not just one bed
    # for the whole party. Populated at approval time by approve_checkin();
    # see ApprovalForm.extra_beds.
    extra_beds = models.ManyToManyField('properties.Bed', blank=True, related_name='guest_stays_extra')
    check_in_date = models.DateField()
    checkout_date = models.DateField()
    guest_count = models.PositiveIntegerField(default=1)
    purpose_of_visit = models.CharField(max_length=180)
    booking_source = models.CharField(max_length=24, choices=GuestCheckinSession.BookingSource.choices, default=GuestCheckinSession.BookingSource.WALK_IN)
    booking_source_other = models.CharField(max_length=120, blank=True)
    # Mirrors session.checkin_source at creation time (same denormalization
    # pattern as booking_source above) so the stay still shows how check-in
    # was started even after `session` is later cleared (SET_NULL) or the
    # session itself expires/gets pruned.
    checkin_source = models.CharField(max_length=20, choices=GuestCheckinSession.CheckinSource.choices, default=GuestCheckinSession.CheckinSource.GUEST_QR)
    room_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PENDING)
    payment_status = models.CharField(max_length=16, choices=PaymentStatus.choices, default=PaymentStatus.UNPAID)
    receptionist = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    checked_out_at = models.DateTimeField(null=True, blank=True)
    checkout_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='guest_checkouts')
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.guest} - {self.check_in_date}'

    @property_decorator
    def booking_source_label(self):
        if self.booking_source == GuestCheckinSession.BookingSource.OTHER and self.booking_source_other:
            return self.booking_source_other
        return self.get_booking_source_display()

    @property_decorator
    def room_price_label(self):
        if self.room_price is None:
            return 'Pending Price' if self.booking_source != GuestCheckinSession.BookingSource.WALK_IN else 'Required'
        return f'₹{self.room_price}'

    @property_decorator
    def all_beds(self):
        """Every bed occupied by this stay's party — the primary bed first,
        then any extra_beds, in a stable order."""
        beds = list(self.extra_beds.select_related('room').order_by('room__name', 'label'))
        if self.bed_id:
            beds.insert(0, self.bed)
        return beds

    @property_decorator
    def bed_label(self):
        beds = self.all_beds
        if not beds:
            return ''
        return ', '.join(f'{bed.room.name} / {bed.label}' for bed in beds)

    @property_decorator
    def stay_nights(self):
        return max((self.checkout_date - self.check_in_date).days, 1)

    @property_decorator
    def room_charge_total(self):
        if self.room_price is None:
            return None
        return self.room_price * self.stay_nights

    def clean(self):
        if self.bed and self.bed.room.property_id != self.property_id:
            raise ValidationError('Bed must belong to the same property as the stay.')
        if self.bed and not self.bed.room.allows_guest_gender(self.guest.gender):
            raise ValidationError('Guest gender is not allowed in the selected dorm.')
        if self.booking_source == GuestCheckinSession.BookingSource.WALK_IN and self.room_price is None:
            raise ValidationError('Room price is required for walk-in guests.')


class GuestTravelDetail(models.Model):
    """Passport/visa/travel data required for Form C (India FRRO arrival report).

    One row per international check-in — created across the travel_passport/
    travel_visa/travel_address wizard steps and read back by guests/c_form.py
    to render the government form. All fields are DB-nullable; "required"-ness
    for a given foreign guest is enforced by validate_c_form_completeness()
    in guests/c_form.py, not by schema constraints (same approach already
    used for GuestStay.purpose_of_visit).
    """

    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name='travel_details')
    session = models.ForeignKey(GuestCheckinSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='travel_detail')
    stay = models.OneToOneField(GuestStay, on_delete=models.CASCADE, null=True, blank=True, related_name='travel_detail')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='guest_travel_details')

    # Passport — Form C fields 8-11
    passport_number = models.CharField(max_length=30, blank=True)
    passport_place_of_issue = models.CharField(max_length=120, blank=True)
    passport_issue_date = models.DateField(null=True, blank=True)
    passport_expiry_date = models.DateField(null=True, blank=True)

    # Visa — Form C fields 12-16
    visa_number = models.CharField(max_length=30, blank=True)
    visa_issue_date = models.DateField(null=True, blank=True)
    visa_expiry_date = models.DateField(null=True, blank=True)
    visa_type = models.CharField(max_length=60, blank=True)
    visa_place_of_issue = models.CharField(max_length=120, blank=True)

    # Travel / arrival — Form C fields 6, 17, 18, 22, 23, 24
    india_reference_address = models.TextField(blank=True)
    arrived_from = models.CharField(max_length=120, blank=True)
    date_of_arrival_in_india = models.DateField(null=True, blank=True)
    employed_in_india = models.BooleanField(default=False)
    purpose_of_visit_c_form = models.CharField(max_length=32, blank=True)
    next_destination = models.CharField(max_length=120, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.guest} travel details'

    def clean(self):
        if self.passport_issue_date and self.passport_expiry_date and self.passport_issue_date > self.passport_expiry_date:
            raise ValidationError('Passport issue date must be before its expiry date.')
        if self.visa_issue_date and self.visa_expiry_date and self.visa_issue_date > self.visa_expiry_date:
            raise ValidationError('Visa issue date must be before its expiry date.')
        if self.stay_id:
            if self.passport_expiry_date and self.passport_expiry_date <= self.stay.checkout_date:
                raise ValidationError('Passport must be valid beyond the checkout date.')
            if self.visa_expiry_date and self.visa_expiry_date < self.stay.checkout_date:
                raise ValidationError('Visa must remain valid through the checkout date.')


_ID_TYPE_TO_DOCUMENT_TYPE = {
    'PAN Card': 'pan_card',
    'Driving License': 'driving_licence',
    'Passport': 'passport_bio',
    'Aadhaar Card': 'aadhaar_other_id',
    'Voter ID': 'aadhaar_other_id',
    'Other Government ID': 'aadhaar_other_id',
}


def document_type_for_id_type(id_type):
    """Best-effort mapping from Guest.id_type free text to a GuestDocument
    category, used when saving a new upload so the vault can bucket ID
    proofs by type instead of lumping everything under generic "ID Proof".
    Falls back to ID_PROOF for anything unrecognised — never raises.
    """
    return _ID_TYPE_TO_DOCUMENT_TYPE.get(id_type, 'id_proof')


class GuestDocument(models.Model):
    class DocumentType(models.TextChoices):
        ID_PROOF = 'id_proof', 'ID Proof'
        PAN_CARD = 'pan_card', 'PAN Card'
        AADHAAR_OTHER_ID = 'aadhaar_other_id', 'Aadhaar / Other Government ID'
        DRIVING_LICENCE = 'driving_licence', 'Driving Licence'
        PASSPORT_BIO = 'passport_bio', 'Passport (bio page)'
        VISA_PAGE = 'visa_page', 'Visa page'
        OTHER = 'other', 'Other document'

    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name='documents')
    session = models.ForeignKey(GuestCheckinSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='documents')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='guest_documents')
    document_type = models.CharField(max_length=20, choices=DocumentType.choices, default=DocumentType.ID_PROOF)
    file = models.FileField(
        upload_to=private_upload_path,
        storage=get_private_storage,
        validators=[FileExtensionValidator(['jpg', 'jpeg', 'png', 'webp', 'pdf'])],
    )
    original_filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=120, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    compressed = models.BooleanField(default=False)
    delete_after = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.guest} ID proof'

    def save(self, *args, **kwargs):
        if not self.delete_after:
            self.delete_after = timezone.now() + timedelta(days=getattr(settings, 'GUEST_FILE_RETENTION_DAYS', 180))
        super().save(*args, **kwargs)
        if self.guest_id:
            Guest.objects.filter(pk=self.guest_id).update(last_id_uploaded_at=self.created_at or timezone.now())


class DeskUploadLink(models.Model):
    """Single-use, short-lived link behind the "Upload using Phone" QR on
    the reception check-in screen — lets a receptionist's own phone open
    the ID-capture form for one specific guest without logging in, so a
    scan can never land on, or be reused for, a different guest. Not the
    guest's own self-check-in session/cookie (guests/views._session_from_request)
    — this authenticates purely by the unguessable token plus expiry plus
    single use, since it's a different device than the one the reception
    staff member is signed into."""
    EXPIRY_MINUTES = 5
    # document_type value for one link that collects both the passport bio
    # page and the visa page (the foreign-guest travel screen).
    PASSPORT_AND_VISA = 'passport_visa'

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    session = models.ForeignKey(GuestCheckinSession, on_delete=models.CASCADE, related_name='desk_upload_links')
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    document = models.ForeignKey(GuestDocument, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    # Blank means "the guest's ID proof", categorised from Guest.id_type on
    # upload. Otherwise a GuestDocument.DocumentType value, or
    # PASSPORT_AND_VISA for the combined passport + visa capture page.
    document_type = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ['-created_at']

    @classmethod
    def new_expiry(cls):
        return timezone.now() + timedelta(minutes=cls.EXPIRY_MINUTES)

    @property
    def is_usable(self):
        return self.consumed_at is None and self.expires_at > timezone.now()


class GuestLivePhoto(models.Model):
    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name='live_photos')
    session = models.ForeignKey(GuestCheckinSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='live_photos')
    stay = models.ForeignKey(GuestStay, on_delete=models.SET_NULL, null=True, blank=True, related_name='live_photos')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='guest_live_photos')
    file = models.ImageField(upload_to=private_upload_path, storage=get_private_storage)
    captured_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    captured_at = models.DateTimeField(default=timezone.now)
    original_filename = models.CharField(max_length=255, blank=True)
    content_type = models.CharField(max_length=120, default='image/jpeg')
    file_size = models.PositiveIntegerField(default=0)
    compressed = models.BooleanField(default=False)
    delete_after = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-captured_at']

    def __str__(self):
        return f'{self.guest} live photo'

    def save(self, *args, **kwargs):
        if not self.delete_after:
            self.delete_after = timezone.now() + timedelta(days=getattr(settings, 'GUEST_FILE_RETENTION_DAYS', 180))
        super().save(*args, **kwargs)


class GuestStayNote(models.Model):
    class NoteType(models.TextChoices):
        GENERAL = 'general', 'General'
        PAYMENT = 'payment', 'Payment'
        ISSUE = 'issue', 'Guest issue'
        CLEANING = 'cleaning', 'Cleaning'
        MAINTENANCE = 'maintenance', 'Maintenance'

    stay = models.ForeignKey(GuestStay, on_delete=models.CASCADE, related_name='stay_notes')
    note_type = models.CharField(max_length=24, choices=NoteType.choices, default=NoteType.GENERAL)
    body = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_note_type_display()} / {self.stay}'


class RoomChange(models.Model):
    stay = models.ForeignKey(GuestStay, on_delete=models.CASCADE, related_name='room_changes')
    from_bed = models.ForeignKey('properties.Bed', on_delete=models.SET_NULL, null=True, blank=True, related_name='room_changes_from')
    to_bed = models.ForeignKey('properties.Bed', on_delete=models.PROTECT, related_name='room_changes_to')
    reason = models.CharField(max_length=220)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-changed_at']

    def clean(self):
        if self.to_bed and self.stay and self.to_bed.room.property_id != self.stay.property_id:
            raise ValidationError('New bed must belong to the same property.')
        if self.to_bed and self.stay and not self.to_bed.room.allows_guest_gender(self.stay.guest.gender):
            raise ValidationError('Guest gender is not allowed in the selected dorm.')

    def __str__(self):
        return f'{self.stay} to {self.to_bed}'
