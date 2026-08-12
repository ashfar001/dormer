import uuid
from datetime import timedelta
from builtins import property as property_decorator

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone


from .storage import PrivateMediaStorage


private_storage = PrivateMediaStorage()


def private_upload_path(instance, filename):
    return f'guest_uploads/{instance.property_id or "unassigned"}/{uuid.uuid4()}_{filename}'


class Guest(models.Model):
    class Gender(models.TextChoices):
        MALE = 'male', 'Male'
        FEMALE = 'female', 'Female'
        OTHER = 'other', 'Other'

    name = models.CharField(max_length=140)
    mobile_number = models.CharField(max_length=20, db_index=True)
    address = models.TextField()
    nationality = models.CharField(max_length=80)
    gender = models.CharField(max_length=12, choices=Gender.choices, default=Gender.MALE)
    id_type = models.CharField(max_length=60)
    id_number = models.CharField(max_length=80, db_index=True)
    last_id_uploaded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.mobile_number})'

    @property_decorator
    def is_foreign(self):
        home_nationalities = {n.strip().lower() for n in getattr(settings, 'DOMESTIC_NATIONALITIES', ['india', 'indian'])}
        nationality = (self.nationality or '').strip().lower()
        return bool(nationality) and nationality not in home_nationalities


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
    otp_code = models.CharField(max_length=6)
    otp_verified = models.BooleanField(default=False)
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='checkin_sessions')
    guest = models.ForeignKey(Guest, on_delete=models.SET_NULL, null=True, blank=True, related_name='checkin_sessions')
    booking = models.ForeignKey('bookings.Booking', on_delete=models.SET_NULL, null=True, blank=True, related_name='checkin_sessions')
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.STARTED)
    progress = models.CharField(max_length=80, default='mobile_submitted')
    booking_type = models.CharField(max_length=24, default='walk_in')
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

    @classmethod
    def new_expiry(cls):
        return timezone.now() + timedelta(hours=6)

    @property_decorator
    def is_expired(self):
        return self.expires_at <= timezone.now()

    def verify_otp(self, code):
        if self.is_expired:
            self.status = self.Status.EXPIRED
            self.save(update_fields=['status', 'updated_at'])
            return False
        if self.otp_code != code:
            return False
        self.otp_verified = True
        self.status = self.Status.OTP_VERIFIED
        self.progress = 'otp_verified'
        self.verification_status = 'OTP verified'
        self.save(update_fields=['otp_verified', 'status', 'progress', 'verification_status', 'updated_at'])
        return True

    def expire(self):
        self.status = self.Status.EXPIRED
        self.save(update_fields=['status', 'updated_at'])


class GuestStay(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        CHECKED_OUT = 'checked_out', 'Checked-out'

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
    check_in_date = models.DateField()
    checkout_date = models.DateField()
    guest_count = models.PositiveIntegerField(default=1)
    purpose_of_visit = models.CharField(max_length=180)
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

    def clean(self):
        if self.bed and self.bed.room.property_id != self.property_id:
            raise ValidationError('Bed must belong to the same property as the stay.')
        if self.bed and not self.bed.room.allows_guest_gender(self.guest.gender):
            raise ValidationError('Guest gender is not allowed in the selected dorm.')


class GuestDocument(models.Model):
    class DocumentType(models.TextChoices):
        ID_PROOF = 'id_proof', 'ID Proof'
        PASSPORT = 'passport', 'Passport'
        VISA = 'visa', 'Visa'
        OTHER = 'other', 'Other document'

    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name='documents')
    session = models.ForeignKey(GuestCheckinSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='documents')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='guest_documents')
    document_type = models.CharField(max_length=16, choices=DocumentType.choices, default=DocumentType.ID_PROOF)
    file = models.FileField(
        upload_to=private_upload_path,
        storage=private_storage,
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
        return f'{self.guest} {self.get_document_type_display()}'

    def save(self, *args, **kwargs):
        if not self.delete_after:
            self.delete_after = timezone.now() + timedelta(days=getattr(settings, 'GUEST_FILE_RETENTION_DAYS', 180))
        super().save(*args, **kwargs)
        if self.guest_id:
            Guest.objects.filter(pk=self.guest_id).update(last_id_uploaded_at=self.created_at or timezone.now())


class GuestLivePhoto(models.Model):
    guest = models.ForeignKey(Guest, on_delete=models.CASCADE, related_name='live_photos')
    session = models.ForeignKey(GuestCheckinSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='live_photos')
    stay = models.ForeignKey(GuestStay, on_delete=models.SET_NULL, null=True, blank=True, related_name='live_photos')
    property = models.ForeignKey('properties.Property', on_delete=models.CASCADE, related_name='guest_live_photos')
    file = models.ImageField(upload_to=private_upload_path, storage=private_storage)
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
