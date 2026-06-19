from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from bookings.models import Booking
from properties.models import Bed, Property, Room

from .models import Guest, GuestCheckinSession, GuestDocument, GuestLivePhoto, GuestStay
from .services import approve_checkin, change_room, checkout_stay, expire_pending_sessions


class DormerPMSTestCase(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test Hostel', code='test-hostel')
        self.other_property = Property.objects.create(name='Other Hostel', code='other-hostel')
        self.mixed_room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        self.female_room = Room.objects.create(property=self.property, name='F1', dorm_gender=Room.DormGender.FEMALE)
        self.bed = Bed.objects.create(room=self.mixed_room, label='A')
        self.female_bed = Bed.objects.create(room=self.female_room, label='F-A')
        self.user = get_user_model().objects.create_user(username='reception', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.save()
        self.other_user = get_user_model().objects.create_user(username='other', password='pass12345')
        self.other_user.staff_profile.property = self.other_property
        self.other_user.staff_profile.save()
        self.guest = Guest.objects.create(
            name='Asha Kumar',
            mobile_number='9999999999',
            address='Test address',
            nationality='Indian',
            gender=Guest.Gender.MALE,
            id_type='Passport',
            id_number='P123',
        )
        self.session = GuestCheckinSession.objects.create(
            mobile_number=self.guest.mobile_number,
            otp_code='123456',
            otp_verified=True,
            property=self.property,
            guest=self.guest,
            expires_at=GuestCheckinSession.new_expiry(),
            status=GuestCheckinSession.Status.PENDING_RECEPTION,
        )
        self.stay = GuestStay.objects.create(
            guest=self.guest,
            property=self.property,
            session=self.session,
            check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=1),
            guest_count=1,
            purpose_of_visit='Tourism',
        )
        self.document = GuestDocument.objects.create(
            guest=self.guest,
            session=self.session,
            property=self.property,
            file=SimpleUploadedFile('id.jpg', b'test-image', content_type='image/jpeg'),
            original_filename='id.jpg',
            content_type='image/jpeg',
            file_size=10,
        )
        self.live_photo = GuestLivePhoto.objects.create(
            guest=self.guest,
            session=self.session,
            stay=self.stay,
            property=self.property,
            file=SimpleUploadedFile('live.jpg', b'test-image', content_type='image/jpeg'),
            original_filename='live.jpg',
            file_size=10,
        )


class GuestCheckinSessionTests(DormerPMSTestCase):
    def test_otp_verification_updates_session(self):
        self.session.otp_verified = False
        self.session.status = GuestCheckinSession.Status.STARTED
        self.session.save()

        self.assertTrue(self.session.verify_otp('123456'))
        self.session.refresh_from_db()
        self.assertTrue(self.session.otp_verified)
        self.assertEqual(self.session.status, GuestCheckinSession.Status.OTP_VERIFIED)

    def test_expire_pending_sessions_releases_bed_lock(self):
        self.session.expires_at = timezone.now() - timedelta(minutes=1)
        self.session.save()
        self.bed.status = Bed.Status.RESERVED
        self.bed.reserved_by_session = self.session
        self.bed.locked_until = timezone.now() - timedelta(minutes=1)
        self.bed.save()

        self.assertEqual(expire_pending_sessions(), 1)
        self.session.refresh_from_db()
        self.bed.refresh_from_db()
        self.assertEqual(self.session.status, GuestCheckinSession.Status.EXPIRED)
        self.assertEqual(self.bed.status, Bed.Status.AVAILABLE)
        self.assertIsNone(self.bed.reserved_by_session)


class ApprovalRuleTests(DormerPMSTestCase):
    def test_approval_assigns_bed_and_writes_audit_log(self):
        booking = Booking.objects.create(
            property=self.property,
            guest=self.guest,
            booking_type=Booking.BookingType.WALK_IN,
            status=Booking.Status.RESERVED,
            check_in_date=self.stay.check_in_date,
            checkout_date=self.stay.checkout_date,
            guest_count=1,
        )
        self.session.booking = booking
        self.session.save()
        self.stay.booking = booking
        self.stay.save()
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID)

        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        self.session.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual(self.stay.status, GuestStay.Status.APPROVED)
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.PAID)
        self.assertEqual(self.bed.status, Bed.Status.OCCUPIED)
        self.assertEqual(self.session.status, GuestCheckinSession.Status.APPROVED)
        self.assertEqual(booking.status, Booking.Status.CHECKED_IN)
        self.assertTrue(AuditLog.objects.filter(action='checkin.approved').exists())

    def test_dorm_gender_rule_blocks_invalid_assignment(self):
        with self.assertRaises(ValidationError):
            approve_checkin(self.session, self.female_bed.pk, self.user)

    def test_unavailable_bed_cannot_be_assigned(self):
        self.bed.status = Bed.Status.OCCUPIED
        self.bed.save()

        with self.assertRaises(ValidationError):
            approve_checkin(self.session, self.bed.pk, self.user)

    def test_approval_without_stay_details_is_controlled_error(self):
        self.stay.delete()

        with self.assertRaisesMessage(ValidationError, 'Stay details are missing'):
            approve_checkin(self.session, self.bed.pk, self.user)

    def test_checkout_requires_paid_payment_and_releases_bed(self):
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID)
        self.stay.refresh_from_db()

        checkout_stay(self.stay, self.user, Bed.Status.CLEANING)

        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        self.assertEqual(self.stay.status, GuestStay.Status.CHECKED_OUT)
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)

    def test_room_change_moves_old_bed_to_cleaning_and_new_bed_to_occupied(self):
        new_bed = Bed.objects.create(room=self.mixed_room, label='B')
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID)
        self.stay.refresh_from_db()

        change_room(self.stay, new_bed.pk, self.user, 'Guest requested lower bed')

        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        new_bed.refresh_from_db()
        self.assertEqual(self.stay.bed, new_bed)
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)
        self.assertEqual(new_bed.status, Bed.Status.OCCUPIED)


class SecureFileTests(DormerPMSTestCase):
    def test_staff_same_property_can_view_secure_document(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('secure:document', args=[self.document.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action='secure.document_viewed').exists())

    def test_staff_other_property_cannot_view_secure_document(self):
        self.client.login(username='other', password='pass12345')
        response = self.client.get(reverse('secure:document', args=[self.document.pk]))
        self.assertEqual(response.status_code, 404)


class ReceptionViewTests(DormerPMSTestCase):
    def test_reception_desk_qr_points_to_guest_self_checkin(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:desk_qr'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '/qr/test-hostel/')
        self.assertContains(response, 'Guests verify their own mobile number')

    def test_duplicate_guest_warning_is_visible(self):
        Guest.objects.create(
            name='Returning Guest',
            mobile_number='1111111111',
            address='Old address',
            nationality='Indian',
            gender=Guest.Gender.MALE,
            id_type='Passport',
            id_number='P123',
        )
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:checkin_detail', args=[self.session.pk]))
        self.assertContains(response, 'Possible returning guest')
