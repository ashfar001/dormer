import base64
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import StaffProfile
from audit.models import AuditLog
from bookings.models import Booking
from properties.models import Bed, Property, Room

from .c_form import validate_c_form_completeness
from .models import Guest, GuestCheckinSession, GuestDocument, GuestLivePhoto, GuestStay, GuestTravelDetail, document_type_for_id_type
from .otp_service import check_rate_limit, generate_otp, hash_otp, verify_otp
from .passport_scan import FieldExtraction, PassportScanResult
from .services import approve_checkin, change_room, checkout_stay, expire_pending_sessions, extend_stay, reject_checkin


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
            otp_code=hash_otp('123456'),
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
    def test_reception_can_delete_document_before_approval_only(self):
        self.client.force_login(self.user)
        url = reverse('reception:delete_document', args=[self.session.pk, self.document.pk])
        self.assertContains(self.client.get(reverse('reception:checkin_detail', args=[self.session.pk])), url)

        other = self.client_class()
        other.force_login(self.other_user)
        self.assertEqual(other.post(url).status_code, 404)
        self.assertTrue(GuestDocument.objects.filter(pk=self.document.pk).exists())

        self.client.post(url)
        self.assertFalse(GuestDocument.objects.filter(pk=self.document.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action='guest.document_deleted').exists())

    def test_document_cannot_be_deleted_after_approval(self):
        approve_checkin(self.session, self.bed.pk, self.user, room_price=1000)
        self.client.force_login(self.user)
        self.client.post(reverse('reception:delete_document', args=[self.session.pk, self.document.pk]))
        self.assertTrue(GuestDocument.objects.filter(pk=self.document.pk).exists())

    def test_approval_does_not_require_id_document_or_live_photo(self):
        self.document.delete()
        self.live_photo.delete()
        approve_checkin(self.session, self.bed.pk, self.user, room_price=1000)
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.status, GuestStay.Status.APPROVED)
        self.assertEqual(self.stay.bed, self.bed)

    def test_approve_view_does_not_require_id_document_or_live_photo(self):
        self.document.delete()
        self.live_photo.delete()
        self.client.force_login(self.user)
        response = self.client.post(reverse('reception:approve', args=[self.session.pk]), {
            'bed': self.bed.pk,
            'payment_status': GuestStay.PaymentStatus.UNPAID,
            'booking_source': GuestCheckinSession.BookingSource.WALK_IN,
            'room_price': '1000',
        })
        self.assertRedirects(response, reverse('reception:dashboard'), fetch_redirect_response=False)
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.status, GuestStay.Status.APPROVED)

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
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID, room_price=1000)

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

    def test_checkout_saves_data_and_releases_bed(self):
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID, room_price=1000)
        self.stay.refresh_from_db()

        cleaned_data = {
            'bed_status': Bed.Status.CLEANING,
            'room_price': 1000,
            'amount_paid': 0,
            'payment_method': '',
            'payment_status': 'paid',
            'reference': '',
            'notes': ''
        }
        checkout_stay(self.stay, self.user, cleaned_data)

        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        self.assertEqual(self.stay.status, GuestStay.Status.CHECKED_OUT)
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)

    def test_room_change_moves_old_bed_to_cleaning_and_new_bed_to_occupied(self):
        new_bed = Bed.objects.create(room=self.mixed_room, label='B')
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID, room_price=1000)
        self.stay.refresh_from_db()

        change_room(self.stay, new_bed.pk, self.user, 'Guest requested lower bed')

        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        new_bed.refresh_from_db()
        self.assertEqual(self.stay.bed, new_bed)
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)
        self.assertEqual(new_bed.status, Bed.Status.OCCUPIED)

    def test_stay_detail_renders_the_visual_bed_picker(self):
        new_bed = Bed.objects.create(room=self.mixed_room, label='B')
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID, room_price=1000)
        self.stay.refresh_from_db()
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:stay_detail', args=[self.stay.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'changeRoomMap')
        self.assertContains(response, f'<option value="{new_bed.pk}">')

    def test_change_room_view_moves_bed_via_the_hidden_to_bed_field(self):
        new_bed = Bed.objects.create(room=self.mixed_room, label='B')
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID, room_price=1000)
        self.stay.refresh_from_db()
        self.client.login(username='reception', password='pass12345')
        response = self.client.post(reverse('reception:change_room', args=[self.stay.pk]), {
            'to_bed': new_bed.pk, 'reason': 'Guest requested lower bed',
        })
        self.assertRedirects(response, reverse('reception:stay_detail', args=[self.stay.pk]))
        self.stay.refresh_from_db()
        new_bed.refresh_from_db()
        self.assertEqual(self.stay.bed, new_bed)
        self.assertEqual(new_bed.status, Bed.Status.OCCUPIED)


class MultiBedPartyTests(DormerPMSTestCase):
    """guest_count > 1 must reserve one bed per person, not just one bed for
    the whole party — see approve_checkin's extra_bed_ids handling."""

    def setUp(self):
        super().setUp()
        self.stay.guest_count = 3
        self.stay.save(update_fields=['guest_count'])
        self.bed2 = Bed.objects.create(room=self.mixed_room, label='B')
        self.bed3 = Bed.objects.create(room=self.mixed_room, label='C')

    def test_approval_with_matching_guest_count_occupies_all_beds(self):
        approve_checkin(
            self.session, self.bed.pk, self.user, room_price=1000,
            extra_bed_ids=[self.bed2.pk, self.bed3.pk],
        )
        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        self.bed2.refresh_from_db()
        self.bed3.refresh_from_db()
        self.assertEqual(self.stay.bed, self.bed)
        self.assertEqual(set(self.stay.extra_beds.values_list('pk', flat=True)), {self.bed2.pk, self.bed3.pk})
        self.assertEqual(self.bed.status, Bed.Status.OCCUPIED)
        self.assertEqual(self.bed2.status, Bed.Status.OCCUPIED)
        self.assertEqual(self.bed3.status, Bed.Status.OCCUPIED)
        self.assertEqual(set(self.stay.all_beds), {self.bed, self.bed2, self.bed3})

    def test_approval_rejects_bed_count_mismatch(self):
        with self.assertRaisesMessage(ValidationError, 'This stay is for 3 guest(s) but 2 bed(s) were selected'):
            approve_checkin(self.session, self.bed.pk, self.user, room_price=1000, extra_bed_ids=[self.bed2.pk])

    def test_approval_rejects_unavailable_extra_bed(self):
        self.bed2.status = Bed.Status.OCCUPIED
        self.bed2.save()
        with self.assertRaises(ValidationError):
            approve_checkin(
                self.session, self.bed.pk, self.user, room_price=1000,
                extra_bed_ids=[self.bed2.pk, self.bed3.pk],
            )

    def test_approval_rejects_primary_bed_reused_as_extra(self):
        with self.assertRaises(ValidationError):
            approve_checkin(
                self.session, self.bed.pk, self.user, room_price=1000,
                extra_bed_ids=[self.bed.pk, self.bed2.pk],
            )

    def test_checkout_releases_every_bed_in_the_party(self):
        approve_checkin(
            self.session, self.bed.pk, self.user, room_price=1000,
            extra_bed_ids=[self.bed2.pk, self.bed3.pk],
        )
        self.stay.refresh_from_db()
        cleaned_data = {
            'bed_status': Bed.Status.CLEANING, 'room_price': 1000, 'amount_paid': 0,
            'payment_method': '', 'payment_status': 'paid', 'reference': '', 'notes': '',
        }
        checkout_stay(self.stay, self.user, cleaned_data)
        self.bed.refresh_from_db()
        self.bed2.refresh_from_db()
        self.bed3.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)
        self.assertEqual(self.bed2.status, Bed.Status.CLEANING)
        self.assertEqual(self.bed3.status, Bed.Status.CLEANING)

    def test_change_room_moves_the_whole_party_at_once(self):
        approve_checkin(
            self.session, self.bed.pk, self.user, room_price=1000,
            extra_bed_ids=[self.bed2.pk, self.bed3.pk],
        )
        self.stay.refresh_from_db()
        new_bed1 = Bed.objects.create(room=self.mixed_room, label='D')
        new_bed2 = Bed.objects.create(room=self.mixed_room, label='E')
        new_bed3 = Bed.objects.create(room=self.mixed_room, label='F')

        change_room(
            self.stay, new_bed1.pk, self.user, 'Party moved to bigger dorm',
            extra_to_bed_ids=[new_bed2.pk, new_bed3.pk],
        )

        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        self.bed2.refresh_from_db()
        self.bed3.refresh_from_db()
        new_bed1.refresh_from_db()
        new_bed2.refresh_from_db()
        new_bed3.refresh_from_db()
        self.assertEqual(self.stay.bed, new_bed1)
        self.assertEqual(set(self.stay.extra_beds.values_list('pk', flat=True)), {new_bed2.pk, new_bed3.pk})
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)
        self.assertEqual(self.bed2.status, Bed.Status.CLEANING)
        self.assertEqual(self.bed3.status, Bed.Status.CLEANING)
        self.assertEqual(new_bed1.status, Bed.Status.OCCUPIED)
        self.assertEqual(new_bed2.status, Bed.Status.OCCUPIED)
        self.assertEqual(new_bed3.status, Bed.Status.OCCUPIED)

    def test_change_room_rejects_a_bed_count_mismatch_for_a_party(self):
        approve_checkin(
            self.session, self.bed.pk, self.user, room_price=1000,
            extra_bed_ids=[self.bed2.pk, self.bed3.pk],
        )
        self.stay.refresh_from_db()
        new_bed1 = Bed.objects.create(room=self.mixed_room, label='D')
        with self.assertRaisesMessage(ValidationError, 'currently has 3 beds'):
            change_room(self.stay, new_bed1.pk, self.user, 'Guest requested move')

    def test_bed_label_lists_the_whole_party(self):
        approve_checkin(
            self.session, self.bed.pk, self.user, room_price=1000,
            extra_bed_ids=[self.bed2.pk, self.bed3.pk],
        )
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.bed_label, 'M1 / A, M1 / B, M1 / C')

    def test_change_room_view_moves_a_party_via_the_visual_picker_fields(self):
        approve_checkin(
            self.session, self.bed.pk, self.user, room_price=1000,
            extra_bed_ids=[self.bed2.pk, self.bed3.pk],
        )
        self.stay.refresh_from_db()
        new_bed1 = Bed.objects.create(room=self.mixed_room, label='D')
        new_bed2 = Bed.objects.create(room=self.mixed_room, label='E')
        new_bed3 = Bed.objects.create(room=self.mixed_room, label='F')
        self.client.login(username='reception', password='pass12345')

        response = self.client.post(reverse('reception:change_room', args=[self.stay.pk]), {
            'to_bed': new_bed1.pk, 'to_extra_beds': [new_bed2.pk, new_bed3.pk], 'reason': 'Bigger dorm',
        })
        self.assertRedirects(response, reverse('reception:stay_detail', args=[self.stay.pk]))
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.bed, new_bed1)
        self.assertEqual(set(self.stay.extra_beds.values_list('pk', flat=True)), {new_bed2.pk, new_bed3.pk})


class CheckoutBalanceTests(DormerPMSTestCase):
    def setUp(self):
        super().setUp()
        approve_checkin(self.session, self.bed.pk, self.user, room_price=1000)
        self.stay.refresh_from_db()

    def test_full_payment_marks_paid_and_ignores_client_supplied_status(self):
        checkout_stay(self.stay, self.user, {
            'bed_status': Bed.Status.CLEANING,
            'room_price': 1000,
            'amount_paid': 1000,
            'payment_method': 'cash',
            'reference': '',
            'notes': '',
        })
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.PAID)

    def test_zero_payment_cannot_be_marked_paid(self):
        checkout_stay(self.stay, self.user, {
            'bed_status': Bed.Status.CLEANING,
            'room_price': 1000,
            'amount_paid': 0,
            'payment_method': '',
            'reference': '',
            'notes': '',
        })
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.UNPAID)

    def test_partial_payment_marks_partial(self):
        checkout_stay(self.stay, self.user, {
            'bed_status': Bed.Status.CLEANING,
            'room_price': 1000,
            'amount_paid': 400,
            'payment_method': 'cash',
            'reference': '',
            'notes': '',
        })
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.PARTIAL)

    def test_checkout_updates_checkout_date_to_actual_day(self):
        # Stay was booked out for tomorrow; check out today (early checkout).
        checkout_stay(self.stay, self.user, {
            'bed_status': Bed.Status.CLEANING,
            'room_price': 1000,
            'amount_paid': 1000,
            'payment_method': 'cash',
            'reference': '',
            'notes': '',
        })
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.checkout_date, timezone.localdate())

    def test_checkout_just_after_midnight_counts_as_the_new_day(self):
        import datetime
        from unittest import mock

        # 00:30 in India is still the evening before in UTC.
        moment = timezone.make_aware(datetime.datetime.combine(
            timezone.localdate() + datetime.timedelta(days=1), datetime.time(0, 30)))
        with mock.patch('django.utils.timezone.now', return_value=moment):
            checkout_stay(self.stay, self.user, {
                'bed_status': Bed.Status.CLEANING, 'room_price': 1000, 'amount_paid': 1000,
                'payment_method': 'cash', 'reference': '', 'notes': '',
            })
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.checkout_date, timezone.localdate(moment))


class FolioTests(DormerPMSTestCase):
    def setUp(self):
        super().setUp()
        from inventory.models import GuestPurchase, GuestPurchaseItem, InventoryItem

        approve_checkin(self.session, self.bed.pk, self.user, room_price=1000)
        self.stay.refresh_from_db()

        self.product = InventoryItem.objects.create(
            property=self.property,
            name='Water Bottle',
            category=InventoryItem.Category.BEVERAGES,
            current_stock=50,
            low_stock_threshold=5,
            selling_price=20,
        )
        # A room-bill purchase still owed at checkout.
        self.pending_purchase = GuestPurchase.objects.create(
            property=self.property,
            guest=self.guest,
            bill_number='TESTBILL-PENDING',
            subtotal=40,
            total=40,
            payment_method=GuestPurchase.PaymentMethod.ROOM_BILL,
            payment_status=GuestPurchase.PaymentStatus.PENDING,
        )
        GuestPurchaseItem.objects.create(
            purchase=self.pending_purchase, product=self.product, quantity=2, unit_price=20, total_price=40,
        )
        # A POS purchase already paid in cash — should not add to what's owed.
        self.collected_purchase = GuestPurchase.objects.create(
            property=self.property,
            guest=self.guest,
            bill_number='TESTBILL-COLLECTED',
            subtotal=20,
            total=20,
            payment_method=GuestPurchase.PaymentMethod.CASH,
            payment_status=GuestPurchase.PaymentStatus.COLLECTED,
        )
        GuestPurchaseItem.objects.create(
            purchase=self.collected_purchase, product=self.product, quantity=1, unit_price=20, total_price=20,
        )

    def test_pending_only_folio_excludes_already_settled_purchases(self):
        from .billing import build_folio
        from inventory.models import GuestPurchase

        folio = build_folio(self.stay, purchase_statuses=[GuestPurchase.PaymentStatus.PENDING])
        self.assertEqual(folio['purchase_total'], 40)
        self.assertEqual(folio['grand_total'], 1040)  # room 1000 + pending 40
        self.assertEqual(folio['balance_due'], 1040)

    def test_full_folio_includes_all_purchases_but_nets_out_settled_ones(self):
        from finance.models import Payment
        from .billing import build_folio

        # The collected purchase's matching payment.
        Payment.objects.create(
            property=self.property, guest=self.guest, amount=20,
            method=Payment.Method.CASH, status=Payment.Status.COLLECTED,
        )
        folio = build_folio(self.stay)
        self.assertEqual(folio['purchase_total'], 60)  # 40 pending + 20 collected
        self.assertEqual(folio['grand_total'], 1060)
        self.assertEqual(folio['amount_paid'], 20)
        self.assertEqual(folio['balance_due'], 1040)  # only the pending 40 + room remain owed

    def test_returning_guest_old_stay_money_does_not_leak_into_new_stay(self):
        """A previous visit's payment and paid POS bill must not change the
        new stay's bill (it used to show a negative balance due)."""
        from finance.models import Payment
        from inventory.models import GuestPurchase
        from .billing import build_folio, stay_payments, stay_purchases
        from .services import compute_stay_balance

        old_stay = GuestStay.objects.create(
            guest=self.guest, property=self.property, status=GuestStay.Status.CHECKED_OUT,
            check_in_date=self.stay.check_in_date - timedelta(days=30),
            checkout_date=self.stay.check_in_date - timedelta(days=28),
            checked_out_at=timezone.now() - timedelta(days=28),
            guest_count=1, purpose_of_visit='Tourism', room_price=900,
        )
        old_payment = Payment.objects.create(
            property=self.property, guest=self.guest, stay=old_stay, amount=2796,
            method=Payment.Method.CASH, status=Payment.Status.COLLECTED,
            paid_at=timezone.now() - timedelta(days=28),
        )
        # The collected POS bill was bought during the old visit.
        GuestPurchase.objects.filter(pk=self.collected_purchase.pk).update(
            created_at=timezone.now() - timedelta(days=29),
        )

        self.assertNotIn(old_payment, stay_payments(self.stay))
        self.assertNotIn(self.collected_purchase.pk, stay_purchases(self.stay).values_list('pk', flat=True))
        self.assertIn(self.pending_purchase.pk, stay_purchases(self.stay).values_list('pk', flat=True))

        folio = build_folio(self.stay, purchase_statuses=[GuestPurchase.PaymentStatus.PENDING])
        grand_total, _paid, balance = compute_stay_balance(self.stay)
        self.assertEqual(folio['amount_paid'], 0)
        self.assertEqual(folio['balance_due'], 1040)
        self.assertEqual(folio['balance_due'], balance)
        self.assertEqual(build_folio(self.stay)['purchase_total'], 40)

        self.client.login(username='reception', password='pass12345')
        page = self.client.get(reverse('reception:stay_detail', args=[self.stay.pk]))
        self.assertEqual(page.context['balance_due'], 1040)
        self.assertNotIn(old_payment, list(page.context['payments']))

    def test_folio_groups_purchases_by_category_label(self):
        from .billing import build_folio

        folio = build_folio(self.stay, purchase_statuses=['pending'])
        self.assertEqual(len(folio['purchase_lines']), 1)
        self.assertEqual(folio['purchase_lines'][0]['label'], 'Beverages')

    def test_invoice_pdf_renders_with_real_line_items(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:invoice_pdf', args=[self.stay.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')


class GuestRegisterQueryCountTests(DormerPMSTestCase):
    """Regression guard: guest_register used to run ~7 extra queries per
    guest row (visit count, last stay, payment/purchase totals) on top of
    the base page query set — this pins the query count so it can't creep
    back in as the guest count grows."""

    def setUp(self):
        super().setUp()
        for i in range(15):
            guest = Guest.objects.create(
                name=f'Bulk Guest {i}',
                mobile_number=f'700000{i:04d}',
                address='Test',
                nationality='Indian',
                gender=Guest.Gender.MALE,
                id_type='Passport',
                id_number=f'BULK{i}',
            )
            GuestStay.objects.create(
                guest=guest,
                property=self.property,
                check_in_date=timezone.localdate() - timedelta(days=2),
                checkout_date=timezone.localdate() - timedelta(days=1),
                guest_count=1,
                purpose_of_visit='Tourism',
                status=GuestStay.Status.CHECKED_OUT,
            )
        self.client.login(username='reception', password='pass12345')

    def test_guest_register_query_count_does_not_scale_with_guest_count(self):
        # A fixed, small number of queries regardless of how many guests are
        # on the page — the old per-guest loop scaled at ~7 extra queries
        # per row (400+ queries for 100 guests). 30 = 27 plus three bulk
        # fetches added once for the whole page (not per guest) to compute
        # the loyalty badge: active LoyaltyDiscountTier rows,
        # LoyaltyBookingSourceRule rows, and completed-stay counts. 31 adds
        # the sidebar's Guest POS open-bill badge count (once per page).
        # One more is the fixed query for the open-shift location check.
        with self.assertNumQueries(31):
            self.client.get(reverse('reception:guest_register'))


class ExtendStayTests(DormerPMSTestCase):
    def test_extend_stay_pushes_out_checkout_date(self):
        approve_checkin(self.session, self.bed.pk, self.user, room_price=1000)
        self.stay.refresh_from_db()
        new_date = self.stay.checkout_date + timedelta(days=3)

        extend_stay(self.stay, new_date, self.user)

        self.stay.refresh_from_db()
        self.assertEqual(self.stay.checkout_date, new_date)
        self.assertTrue(AuditLog.objects.filter(action='stay.extended').exists())

    def test_cannot_extend_to_an_earlier_date(self):
        approve_checkin(self.session, self.bed.pk, self.user, room_price=1000)
        self.stay.refresh_from_db()
        with self.assertRaises(ValidationError):
            extend_stay(self.stay, self.stay.checkout_date - timedelta(days=1), self.user)


class RejectCheckinTests(DormerPMSTestCase):
    def test_reject_marks_session_and_stay_and_frees_reserved_bed(self):
        self.bed.status = Bed.Status.RESERVED
        self.bed.reserved_by_session = self.session
        self.bed.save()

        reject_checkin(self.session, self.user, 'Fake ID', request=None)

        self.session.refresh_from_db()
        self.stay.refresh_from_db()
        self.bed.refresh_from_db()
        self.assertEqual(self.session.status, GuestCheckinSession.Status.REJECTED)
        self.assertEqual(self.stay.status, GuestStay.Status.REJECTED)
        self.assertEqual(self.bed.status, Bed.Status.AVAILABLE)
        self.assertIsNone(self.bed.reserved_by_session)
        self.assertTrue(AuditLog.objects.filter(action='checkin.rejected').exists())

    def test_reject_releases_occupied_bed_if_already_assigned(self):
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID, room_price=1000)
        self.session.refresh_from_db()
        # An already-approved session is no longer in a rejectable state,
        # but if a stay somehow still holds an occupied bed while its
        # session is manually reset, reject must still release it.
        self.session.status = GuestCheckinSession.Status.PENDING_RECEPTION
        self.session.save(update_fields=['status'])

        reject_checkin(self.session, self.user, 'Reversed decision', request=None)

        self.bed.refresh_from_db()
        self.stay.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.AVAILABLE)
        self.assertIsNone(self.stay.bed)

    def test_already_rejected_session_cannot_be_rejected_again(self):
        reject_checkin(self.session, self.user, 'Fake ID', request=None)
        with self.assertRaises(ValidationError):
            reject_checkin(self.session, self.user, 'Again', request=None)

    def test_approved_session_cannot_be_rejected(self):
        approve_checkin(self.session, self.bed.pk, self.user, payment_status=GuestStay.PaymentStatus.PAID, room_price=1000)
        self.session.refresh_from_db()
        with self.assertRaises(ValidationError):
            reject_checkin(self.session, self.user, 'Too late', request=None)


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


class GuestFilesVaultTests(DormerPMSTestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_user(username='propadmin', password='adminpass123')
        self.admin_user.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin_user.staff_profile.property = self.property
        self.admin_user.staff_profile.save()
        self.foreign_guest = Guest.objects.create(
            name='John Foreigner',
            mobile_number='8888888888',
            address='Abroad',
            nationality='American',
            gender=Guest.Gender.MALE,
            id_type='Passport',
            id_number='PP999',
            is_foreign_national=True,
        )
        self.passport_doc = GuestDocument.objects.create(
            guest=self.foreign_guest,
            property=self.property,
            document_type=GuestDocument.DocumentType.PASSPORT_BIO,
            file=SimpleUploadedFile('passport.jpg', b'passport-bytes', content_type='image/jpeg'),
            original_filename='passport.jpg',
            file_size=10,
        )
        cache.clear()

    def _unlock_vault(self, password):
        return self.client.post(reverse('vault:vault_reauth'), {'password': password})

    def test_receptionist_cannot_access_guest_files_even_with_direct_url(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('vault:vault_library'))
        self.assertEqual(response.status_code, 403)

    def test_anonymous_user_redirected_to_login(self):
        response = self.client.get(reverse('vault:vault_library'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login/', response.url)

    def test_property_admin_without_reauth_is_redirected_to_verification(self):
        self.client.login(username='propadmin', password='adminpass123')
        response = self.client.get(reverse('vault:vault_library'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('vault:vault_reauth'), response.url)

    def test_wrong_password_does_not_unlock_and_is_logged(self):
        self.client.login(username='propadmin', password='adminpass123')
        response = self._unlock_vault('wrong-password')
        self.assertEqual(response.status_code, 200)
        library_response = self.client.get(reverse('vault:vault_library'))
        self.assertEqual(library_response.status_code, 302)
        self.assertTrue(AuditLog.objects.filter(action='guest_files.reauth_failed').exists())

    def test_repeated_failed_attempts_lock_out_reauth(self):
        self.client.login(username='propadmin', password='adminpass123')
        for _ in range(5):
            self._unlock_vault('wrong-password')
        response = self.client.get(reverse('vault:vault_reauth'))
        self.assertContains(response, 'locked')

    def test_correct_password_unlocks_and_logs_success(self):
        self.client.login(username='propadmin', password='adminpass123')
        response = self._unlock_vault('adminpass123')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(AuditLog.objects.filter(action='guest_files.reauth_success').exists())

        library_response = self.client.get(reverse('vault:vault_library'))
        self.assertEqual(library_response.status_code, 200)
        self.assertContains(library_response, 'Asha Kumar')
        self.assertContains(library_response, 'Foreign Guest')

    def test_domestic_guest_shows_no_foreign_badge(self):
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        response = self.client.get(reverse('vault:vault_library'))
        self.assertContains(response, 'Asha Kumar')
        self.assertNotContains(response, 'Domestic Guest')

    def test_search_matches_document_filename(self):
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        response = self.client.get(reverse('vault:vault_library'), {'q': 'passport.jpg'})
        self.assertContains(response, 'John Foreigner')
        self.assertNotContains(response, 'Asha Kumar')

    def test_exact_date_filter(self):
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        today = timezone.localdate().isoformat()
        response = self.client.get(reverse('vault:vault_library'), {'date': today})
        self.assertContains(response, 'John Foreigner')

        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        empty_response = self.client.get(reverse('vault:vault_library'), {'date': tomorrow})
        self.assertNotContains(empty_response, 'John Foreigner')

    def test_date_range_filter(self):
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        today = timezone.localdate().isoformat()
        response = self.client.get(reverse('vault:vault_library'), {'date_from': today, 'date_to': today})
        self.assertContains(response, 'John Foreigner')

        past = (timezone.localdate() - timedelta(days=5)).isoformat()
        older = (timezone.localdate() - timedelta(days=3)).isoformat()
        empty_response = self.client.get(reverse('vault:vault_library'), {'date_from': past, 'date_to': older})
        self.assertNotContains(empty_response, 'John Foreigner')

    def test_logout_clears_vault_verification(self):
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        self.client.get(reverse('vault:vault_library'))
        self.client.logout()
        self.client.login(username='propadmin', password='adminpass123')
        response = self.client.get(reverse('vault:vault_library'))
        self.assertEqual(response.status_code, 302)

    def test_document_view_and_download_are_audit_logged(self):
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')

        self.client.get(reverse('vault:vault_document', args=[self.passport_doc.pk]))
        self.assertTrue(AuditLog.objects.filter(action='guest_files.document_viewed').exists())

        self.client.get(reverse('vault:vault_document', args=[self.passport_doc.pk]) + '?download=1')
        self.assertTrue(AuditLog.objects.filter(action='guest_files.document_downloaded').exists())

    def test_property_admin_cannot_access_other_property_documents(self):
        other_doc = GuestDocument.objects.create(
            guest=self.guest,
            property=self.other_property,
            document_type=GuestDocument.DocumentType.VISA_PAGE,
            file=SimpleUploadedFile('visa.jpg', b'visa-bytes', content_type='image/jpeg'),
            original_filename='visa.jpg',
            file_size=10,
        )
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        response = self.client.get(reverse('vault:vault_document', args=[other_doc.pk]))
        self.assertEqual(response.status_code, 404)

    def test_settings_page_shows_guest_files_tab_for_property_admin(self):
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        response = self.client.get(reverse('vault:vault_library'))
        self.assertContains(response, 'Guest Files')

    def test_pan_card_upload_categorised_separately_from_generic_id_proof(self):
        self.guest.id_type = 'PAN Card'
        self.guest.save(update_fields=['id_type'])
        pan_doc = GuestDocument.objects.create(
            guest=self.guest, property=self.property,
            document_type=document_type_for_id_type(self.guest.id_type),
            file=SimpleUploadedFile('pan.jpg', b'pan-bytes', content_type='image/jpeg'),
            original_filename='pan.jpg', file_size=10,
        )
        self.assertEqual(pan_doc.document_type, GuestDocument.DocumentType.PAN_CARD)

        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        response = self.client.get(reverse('vault:vault_library'))
        self.assertContains(response, 'PAN CARD')
        self.assertContains(response, 'pan.jpg')

    def test_desk_upload_maps_id_type_to_document_category(self):
        self.guest.id_type = 'Driving License'
        self.guest.save(update_fields=['id_type'])
        self.client.login(username='reception', password='pass12345')
        response = self.client.post(reverse('reception:upload_document', args=[self.session.pk]), {
            'file': SimpleUploadedFile('dl.jpg', b'dl-bytes', content_type='image/jpeg'),
        })
        self.assertEqual(response.status_code, 302)
        newest = GuestDocument.objects.filter(guest=self.guest).order_by('-created_at').first()
        self.assertEqual(newest.document_type, GuestDocument.DocumentType.DRIVING_LICENCE)

    def test_desk_upload_rejects_oversized_file_with_specific_error(self):
        self.client.login(username='reception', password='pass12345')
        oversized = SimpleUploadedFile('big.jpg', b'x' * (16 * 1024 * 1024), content_type='image/jpeg')
        response = self.client.post(
            reverse('reception:upload_document', args=[self.session.pk]),
            {'file': oversized},
            follow=True,
        )
        messages = [str(m) for m in response.context['messages']]
        self.assertTrue(any('maximum allowed is 15MB' in m for m in messages), messages)

    def test_desk_upload_rejects_disallowed_extension_with_specific_error(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.post(
            reverse('reception:upload_document', args=[self.session.pk]),
            {'file': SimpleUploadedFile('id.gif', b'gif-bytes', content_type='image/gif')},
            follow=True,
        )
        messages = [str(m) for m in response.context['messages']]
        self.assertTrue(any('gif' in m.lower() for m in messages), messages)

    def test_existing_legacy_document_types_still_render(self):
        # self.document (from base setUp) is a plain, pre-existing ID_PROOF
        # record — the redesign must not lose or miscategorise it.
        self.client.login(username='propadmin', password='adminpass123')
        self._unlock_vault('adminpass123')
        response = self.client.get(reverse('vault:vault_library'))
        self.assertContains(response, 'ID PROOF')
        self.assertContains(response, self.document.original_filename)


class VaultZipDownloadTests(DormerPMSTestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_user(username='vaultadmin', password='vaultpass123')
        self.admin_user.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin_user.staff_profile.property = self.property
        self.admin_user.staff_profile.save()
        cache.clear()
        self.client.login(username='vaultadmin', password='vaultpass123')
        self.client.post(reverse('vault:vault_reauth'), {'password': 'vaultpass123'})

        self.passport_doc = GuestDocument.objects.create(
            guest=self.guest, property=self.property,
            document_type=GuestDocument.DocumentType.PASSPORT_BIO,
            file=SimpleUploadedFile('passport.jpg', b'passport-bytes', content_type='image/jpeg'),
            original_filename='passport.jpg', file_size=10,
        )
        self.other_id_doc = GuestDocument.objects.create(
            guest=self.guest, property=self.property,
            document_type=GuestDocument.DocumentType.OTHER,
            file=SimpleUploadedFile('extra.pdf', b'%PDF-1.4 extra', content_type='application/pdf'),
            original_filename='extra.pdf', file_size=10,
        )

    def _zip_names(self, response):
        import zipfile
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            return archive.namelist()

    def test_zip_download_filtered_by_category_contains_only_that_category(self):
        response = self.client.get(reverse('vault:vault_zip'), {'doc_type': 'passport'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        names = self._zip_names(response)
        self.assertTrue(any(n.startswith('Passport/') for n in names))
        self.assertFalse(any(n.startswith('Other/') for n in names))

    def test_zip_download_respects_date_range(self):
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        response = self.client.get(reverse('vault:vault_zip'), {'date_from': tomorrow, 'date_to': tomorrow})
        self.assertEqual(response.status_code, 302)  # no matches -> redirected with a message, no empty zip

    def test_zip_download_selected_files_only(self):
        response = self.client.post(reverse('vault:vault_zip'), {'files': [f'document:{self.passport_doc.pk}']})
        self.assertEqual(response.status_code, 200)
        names = self._zip_names(response)
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith('Passport/'))

    def test_zip_selection_ignores_files_outside_property_scope(self):
        foreign_property_doc = GuestDocument.objects.create(
            guest=self.guest, property=self.other_property,
            document_type=GuestDocument.DocumentType.OTHER,
            file=SimpleUploadedFile('cross.jpg', b'cross-bytes', content_type='image/jpeg'),
            original_filename='cross.jpg', file_size=10,
        )
        response = self.client.post(reverse('vault:vault_zip'), {
            'files': [f'document:{self.passport_doc.pk}', f'document:{foreign_property_doc.pk}'],
        })
        self.assertEqual(response.status_code, 200)
        names = self._zip_names(response)
        self.assertEqual(len(names), 1)
        self.assertNotIn('cross.jpg', ''.join(names))

    def test_zip_collision_safe_naming(self):
        GuestDocument.objects.create(
            guest=self.guest, property=self.property,
            document_type=GuestDocument.DocumentType.OTHER,
            file=SimpleUploadedFile('extra.pdf', b'%PDF-1.4 second', content_type='application/pdf'),
            original_filename='extra.pdf', file_size=10,
        )
        response = self.client.get(reverse('vault:vault_zip'), {'doc_type': 'other'})
        names = self._zip_names(response)
        other_names = [n for n in names if n.startswith('Other/')]
        self.assertEqual(len(other_names), 2)
        self.assertEqual(len(set(other_names)), 2)  # no collision — both present under distinct names

    def test_bulk_download_is_audit_logged_without_sensitive_content(self):
        self.client.get(reverse('vault:vault_zip'), {'doc_type': 'passport'})
        log = AuditLog.objects.filter(action='guest_files.bulk_download').latest('created_at')
        self.assertEqual(log.metadata.get('mode'), 'filtered')
        self.assertGreaterEqual(log.metadata.get('file_count'), 1)
        serialized = str(log.metadata)
        self.assertNotIn('passport.jpg', serialized)
        self.assertNotIn('passport-bytes', serialized)

    def test_c_form_appears_in_vault_only_when_complete(self):
        foreign_guest = Guest.objects.create(
            name='Vault Traveler', mobile_number='+19995559999', address='Abroad',
            nationality='United States', gender=Guest.Gender.MALE, id_type='Passport', id_number='V123456',
            is_foreign_national=True, date_of_birth=timezone.localdate() - timedelta(days=365 * 30),
        )
        session = GuestCheckinSession.objects.create(
            mobile_number=foreign_guest.mobile_number, otp_verified=True, guest=foreign_guest, property=self.property,
            expires_at=GuestCheckinSession.new_expiry(), status=GuestCheckinSession.Status.PENDING_RECEPTION,
        )
        stay = GuestStay.objects.create(
            guest=foreign_guest, property=self.property, session=session,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=2),
            guest_count=1, purpose_of_visit='Tourism',
        )
        response = self.client.get(reverse('vault:vault_library'), {'doc_type': 'c_forms'})
        self.assertNotContains(response, f'Form-C-{stay.pk}.pdf')

        GuestTravelDetail.objects.create(
            guest=foreign_guest, session=session, stay=stay, property=self.property,
            passport_number='V123456', passport_place_of_issue='NY',
            passport_issue_date=timezone.localdate() - timedelta(days=300),
            passport_expiry_date=stay.checkout_date + timedelta(days=400),
            visa_number='VZ1', visa_issue_date=timezone.localdate() - timedelta(days=10),
            visa_expiry_date=stay.checkout_date + timedelta(days=10), visa_type='Tourist',
            arrived_from='Dubai', date_of_arrival_in_india=timezone.localdate(),
            purpose_of_visit_c_form='leisure_holiday',
        )
        GuestDocument.objects.create(
            guest=foreign_guest, session=session, property=self.property,
            document_type=GuestDocument.DocumentType.PASSPORT_BIO,
            file=SimpleUploadedFile('p.jpg', b'x', content_type='image/jpeg'),
            original_filename='p.jpg', file_size=1,
        )
        GuestDocument.objects.create(
            guest=foreign_guest, session=session, property=self.property,
            document_type=GuestDocument.DocumentType.VISA_PAGE,
            file=SimpleUploadedFile('v.jpg', b'x', content_type='image/jpeg'),
            original_filename='v.jpg', file_size=1,
        )
        stay.approved_at = timezone.now()
        stay.save(update_fields=['approved_at'])

        response = self.client.get(reverse('vault:vault_library'), {'doc_type': 'c_forms'})
        self.assertContains(response, f'Form-C-{stay.pk}.pdf')
        self.assertContains(response, 'Vault Traveler')
        self.assertContains(response, 'Foreign Guest')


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


def _png_data_uri():
    buffer = BytesIO()
    Image.new('RGB', (4, 4), 'white').save(buffer, format='PNG')
    encoded = base64.b64encode(buffer.getvalue()).decode('ascii')
    return f'data:image/png;base64,{encoded}'


class CaptureLivePhotoTests(DormerPMSTestCase):
    def setUp(self):
        super().setUp()
        self.client.login(username='reception', password='pass12345')
        self.url = reverse('reception:capture_live_photo', args=[self.session.pk])

    def test_valid_image_is_accepted(self):
        response = self.client.post(self.url, {'image_data': _png_data_uri()})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])

    def test_oversized_payload_is_rejected(self):
        # Django's own upload-size guard (DATA_UPLOAD_MAX_MEMORY_SIZE) trips
        # before the view's own size check for a payload this large — both
        # layers reject it, which is the point.
        huge_encoded = base64.b64encode(b'0' * (9 * 1024 * 1024)).decode('ascii')
        response = self.client.post(self.url, {'image_data': f'data:image/png;base64,{huge_encoded}'})
        self.assertEqual(response.status_code, 400)

    def test_non_image_payload_is_rejected(self):
        encoded = base64.b64encode(b'not an image').decode('ascii')
        response = self.client.post(self.url, {'image_data': f'data:image/png;base64,{encoded}'})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])

    def test_get_is_not_allowed(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)


class OTPServiceTests(DormerPMSTestCase):
    """Tests for the OTP service layer (otp_service.py)."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.session.otp_code = hash_otp('482731')
        self.session.otp_created_at = timezone.now()
        self.session.otp_verified = False
        self.session.otp_attempts = 0
        self.session.status = GuestCheckinSession.Status.STARTED
        self.session.save()

    def test_generate_otp_returns_6_digits(self):
        otp = generate_otp()
        self.assertEqual(len(otp), 6)
        self.assertTrue(otp.isdigit())

    def test_generate_otp_is_random(self):
        codes = {generate_otp() for _ in range(20)}
        self.assertGreater(len(codes), 1)

    @override_settings(DEBUG=True, OTP_DEV_SHORTCUT='123456')
    def test_dev_shortcut_always_passes(self):
        success, error = verify_otp(self.session, '123456')
        self.assertTrue(success)
        self.assertIsNone(error)
        self.session.refresh_from_db()
        self.assertTrue(self.session.otp_verified)

    def test_correct_otp_passes(self):
        success, error = verify_otp(self.session, '482731')
        self.assertTrue(success)
        self.assertIsNone(error)
        self.session.refresh_from_db()
        self.assertTrue(self.session.otp_verified)
        self.assertEqual(self.session.status, GuestCheckinSession.Status.OTP_VERIFIED)

    def test_correct_otp_is_single_use(self):
        success, _ = verify_otp(self.session, '482731')
        self.assertTrue(success)
        self.session.refresh_from_db()
        # The stored hash is cleared, so replaying the same code fails.
        success, error = verify_otp(self.session, '482731')
        self.assertFalse(success)
        self.assertEqual(error, 'Invalid OTP.')

    def test_wrong_otp_returns_invalid_error(self):
        success, error = verify_otp(self.session, '000000')
        self.assertFalse(success)
        self.assertEqual(error, 'Invalid OTP.')

    def test_wrong_otp_locks_out_after_max_attempts(self):
        for _ in range(5):
            success, error = verify_otp(self.session, '000000')
            self.assertFalse(success)
            self.session.refresh_from_db()
        success, error = verify_otp(self.session, '482731')
        self.assertFalse(success)
        self.assertIn('Too many', error)

    def test_expired_otp_returns_expiry_error(self):
        self.session.otp_created_at = timezone.now() - timedelta(minutes=6)
        self.session.save()
        success, error = verify_otp(self.session, '482731')
        self.assertFalse(success)
        self.assertIn('expired', error.lower())

    def test_rate_limit_blocks_after_max_requests(self):
        mobile = '+919876500001'
        for _ in range(5):
            allowed, _ = check_rate_limit(mobile)
            self.assertTrue(allowed)
        allowed, error = check_rate_limit(mobile)
        self.assertFalse(allowed)
        self.assertIn('Too many', error)

    @override_settings(DEBUG=True)
    def test_resend_otp_endpoint_returns_new_otp(self):
        s = self.client.session
        s['guest_checkin_session_pk'] = self.session.pk
        s.save()
        response = self.client.post(reverse('guests:otp_resend'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['ok'])
        self.session.refresh_from_db()
        self.assertNotEqual(self.session.otp_code, '482731')  # new OTP generated
        self.assertIsNotNone(self.session.otp_created_at)

    def test_resend_otp_without_session_returns_error(self):
        response = self.client.post(reverse('guests:otp_resend'))
        self.assertEqual(response.status_code, 400)


def _valid_image_bytes():
    buffer = BytesIO()
    Image.new('RGB', (4, 4), 'white').save(buffer, format='JPEG')
    return buffer.getvalue()


class ForeignGuestCFormFlowTests(DormerPMSTestCase):
    """International-guest wizard, review gate, and approve_checkin C Form gate."""

    def setUp(self):
        super().setUp()
        self.foreign_session = GuestCheckinSession.objects.create(
            mobile_number='+19995550001',
            otp_verified=True,
            property=self.property,
            expires_at=GuestCheckinSession.new_expiry(),
            status=GuestCheckinSession.Status.OTP_VERIFIED,
        )
        s = self.client.session
        s['guest_checkin_session_pk'] = self.foreign_session.pk
        s.save()
        self.checkout = timezone.localdate() + timedelta(days=3)

    def _submit_details(self, nationality='United States'):
        return self.client.post(reverse('guests:details'), {
            'name': 'John Traveler',
            'mobile_number': '+19995550001',
            'address': '123 Main St, Springfield, USA',
            'nationality': nationality,
            'email': 'guest@example.com',
            'gender': Guest.Gender.MALE,
            'id_type': 'Passport',
            'id_number': 'X1234567',
            'check_in_date': timezone.localdate().isoformat(),
            'checkout_date': self.checkout.isoformat(),
            'guest_count': 1,
            'purpose_of_visit': 'Tourism',
            'room_preference': '',
        })

    def _complete_travel_detail(self, guest, stay, **overrides):
        defaults = dict(
            guest=guest,
            session=self.foreign_session,
            stay=stay,
            property=self.property,
            passport_number='X1234567',
            passport_place_of_issue='New York',
            passport_issue_date=timezone.localdate() - timedelta(days=300),
            passport_expiry_date=stay.checkout_date + timedelta(days=400),
            visa_number='V9988776',
            visa_issue_date=timezone.localdate() - timedelta(days=10),
            visa_expiry_date=stay.checkout_date + timedelta(days=10),
            visa_type='Tourist',
            visa_place_of_issue='New Delhi',
            arrived_from='Dubai',
            date_of_arrival_in_india=timezone.localdate(),
            purpose_of_visit_c_form='leisure_holiday',
        )
        defaults.update(overrides)
        return GuestTravelDetail.objects.create(**defaults)

    def _add_document(self, guest, document_type):
        return GuestDocument.objects.create(
            guest=guest,
            session=self.foreign_session,
            property=self.property,
            document_type=document_type,
            file=SimpleUploadedFile('doc.jpg', _valid_image_bytes(), content_type='image/jpeg'),
            original_filename='doc.jpg',
            content_type='image/jpeg',
            file_size=10,
        )

    def test_foreign_guest_happy_path_end_to_end(self):
        response = self._submit_details()
        self.assertRedirects(response, reverse('guests:travel_passport'))

        self.foreign_session.refresh_from_db()
        guest = self.foreign_session.guest
        self.assertTrue(guest.is_foreign_national)
        self.assertTrue(guest.requires_c_form)
        stay = guest.stays.get()

        response = self.client.post(reverse('guests:travel_passport'), {
            'date_of_birth': '1990-05-01',
            'passport_number': 'x1234567',
            'passport_place_of_issue': 'New York',
            'passport_issue_date': (timezone.localdate() - timedelta(days=365)).isoformat(),
            'passport_expiry_date': (stay.checkout_date + timedelta(days=400)).isoformat(),
        })
        self.assertRedirects(response, reverse('guests:travel_visa'))
        guest.refresh_from_db()
        self.assertEqual(guest.date_of_birth.isoformat(), '1990-05-01')

        response = self.client.post(reverse('guests:travel_visa'), {
            'visa_number': 'V9988776',
            'visa_issue_date': (timezone.localdate() - timedelta(days=10)).isoformat(),
            'visa_expiry_date': (stay.checkout_date + timedelta(days=10)).isoformat(),
            'visa_type': 'Tourist',
            'visa_place_of_issue': 'New Delhi',
        })
        self.assertRedirects(response, reverse('guests:travel_address'))

        response = self.client.post(reverse('guests:travel_address'), {
            'arrived_from': 'Dubai',
            'date_of_arrival_in_india': timezone.localdate().isoformat(),
            'purpose_of_visit_c_form': 'leisure_holiday',
            'next_destination': '',
            'india_reference_address': '',
        })
        self.assertRedirects(response, reverse('guests:id_upload'))

        response = self.client.post(reverse('guests:id_upload'), {
            'passport_file': SimpleUploadedFile('passport.jpg', _valid_image_bytes(), content_type='image/jpeg'),
            'visa_file': SimpleUploadedFile('visa.jpg', _valid_image_bytes(), content_type='image/jpeg'),
        })
        self.assertRedirects(response, reverse('guests:review'))

        self.foreign_session.refresh_from_db()
        self.assertEqual(self.foreign_session.status, GuestCheckinSession.Status.DETAILS_SUBMITTED)

        response = self.client.get(reverse('guests:review'))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['is_complete'])

        response = self.client.post(reverse('guests:review'))
        self.assertRedirects(response, reverse('guests:status'))
        self.foreign_session.refresh_from_db()
        self.assertEqual(self.foreign_session.status, GuestCheckinSession.Status.PENDING_RECEPTION)

    def test_nepal_guest_skips_wizard(self):
        response = self._submit_details(nationality='Nepal')
        self.assertRedirects(response, reverse('guests:id_upload'))
        self.foreign_session.refresh_from_db()
        guest = self.foreign_session.guest
        self.assertTrue(guest.is_foreign_national)
        self.assertFalse(guest.requires_c_form)

    def test_review_submit_rejects_incomplete_data(self):
        self._submit_details()
        self.foreign_session.refresh_from_db()
        guest = self.foreign_session.guest
        stay = guest.stays.get()
        self._complete_travel_detail(guest, stay, visa_number='', visa_issue_date=None, visa_expiry_date=None, visa_type='')

        response = self.client.post(reverse('guests:review'))
        self.assertEqual(response.status_code, 200)
        self.foreign_session.refresh_from_db()
        self.assertNotEqual(self.foreign_session.status, GuestCheckinSession.Status.PENDING_RECEPTION)
        self.assertIn('Visa number', response.context['missing_fields'])

    def test_approve_checkin_blocks_incomplete_foreign_guest(self):
        self._submit_details()
        self.foreign_session.refresh_from_db()
        guest = self.foreign_session.guest
        stay = guest.stays.get()
        self._add_document(guest, GuestDocument.DocumentType.PASSPORT_BIO)
        self._add_document(guest, GuestDocument.DocumentType.VISA_PAGE)
        GuestLivePhoto.objects.create(
            guest=guest, session=self.foreign_session, stay=stay, property=self.property,
            file=SimpleUploadedFile('live.jpg', _valid_image_bytes(), content_type='image/jpeg'),
            original_filename='live.jpg', file_size=10,
        )
        # No GuestTravelDetail at all — incomplete.
        self.foreign_session.status = GuestCheckinSession.Status.PENDING_RECEPTION
        self.foreign_session.save(update_fields=['status'])
        with self.assertRaises(ValidationError):
            approve_checkin(self.foreign_session, self.bed.pk, self.user)
        stay.refresh_from_db()
        self.assertEqual(stay.status, GuestStay.Status.PENDING)

    def test_approve_checkin_succeeds_for_complete_foreign_guest(self):
        self._submit_details()
        self.foreign_session.refresh_from_db()
        guest = self.foreign_session.guest
        guest.date_of_birth = timezone.localdate() - timedelta(days=365 * 30)
        guest.save(update_fields=['date_of_birth'])
        stay = guest.stays.get()
        self._complete_travel_detail(guest, stay)
        self._add_document(guest, GuestDocument.DocumentType.PASSPORT_BIO)
        self._add_document(guest, GuestDocument.DocumentType.VISA_PAGE)
        GuestLivePhoto.objects.create(
            guest=guest, session=self.foreign_session, stay=stay, property=self.property,
            file=SimpleUploadedFile('live.jpg', _valid_image_bytes(), content_type='image/jpeg'),
            original_filename='live.jpg', file_size=10,
        )
        self.foreign_session.status = GuestCheckinSession.Status.PENDING_RECEPTION
        self.foreign_session.save(update_fields=['status'])
        result = approve_checkin(self.foreign_session, self.bed.pk, self.user, room_price=1000)
        self.assertEqual(result.status, GuestStay.Status.APPROVED)

    def test_domestic_flow_redirect_chain_unchanged(self):
        session = GuestCheckinSession.objects.create(
            mobile_number='+919000000002',
            otp_verified=True,
            property=self.property,
            expires_at=GuestCheckinSession.new_expiry(),
            status=GuestCheckinSession.Status.OTP_VERIFIED,
        )
        s = self.client.session
        s['guest_checkin_session_pk'] = session.pk
        s.save()
        tomorrow = timezone.localdate() + timedelta(days=1)
        response = self.client.post(reverse('guests:details'), {
            'name': 'Local Guest',
            'mobile_number': '+919000000002',
            'address': 'Local address',
            'nationality': 'India',
            'gender': Guest.Gender.MALE,
            'id_type': 'Aadhaar Card',
            'id_number': 'A1',
            'check_in_date': timezone.localdate().isoformat(),
            'checkout_date': tomorrow.isoformat(),
            'guest_count': 1,
            'purpose_of_visit': 'Tourism',
            'room_preference': '',
        })
        self.assertRedirects(response, reverse('guests:id_upload'))

        response = self.client.post(reverse('guests:id_upload'), {
            'file': SimpleUploadedFile('id.jpg', _valid_image_bytes(), content_type='image/jpeg'),
        })
        self.assertRedirects(response, reverse('guests:status'))
        session.refresh_from_db()
        self.assertEqual(session.status, GuestCheckinSession.Status.PENDING_RECEPTION)

    def _desk_details_payload(self, **overrides):
        payload = {
            'name': 'Desk Guest',
            'mobile_number': '+919000000009',
            'address': 'Somewhere',
            'nationality': 'India',
            'email': 'guest@example.com',
            'gender': Guest.Gender.MALE,
            'id_type': 'Passport',
            'id_number': '',
            'check_in_date': timezone.localdate().isoformat(),
            'checkout_date': (timezone.localdate() + timedelta(days=1)).isoformat(),
            'guest_count': 1,
            'purpose_of_visit': 'Tourism',
            'room_preference': '',
        }
        payload.update(overrides)
        return payload

    def test_international_toggle_routes_desk_checkin_to_c_form(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('reception:desk_checkin_details'),
            self._desk_details_payload(guest_type='international', nationality='France'),
        )
        guest = Guest.objects.get(mobile_number='+919000000009')
        self.assertTrue(guest.is_foreign_national)
        self.assertTrue(guest.requires_c_form)
        session = guest.checkin_sessions.get()
        self.assertRedirects(response, reverse('reception:desk_checkin_travel', args=[session.pk]))

    def test_international_toggle_requires_a_foreign_country(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('reception:desk_checkin_details'),
            self._desk_details_payload(guest_type='international', nationality='India'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('nationality', response.context['form'].errors)
        self.assertFalse(Guest.objects.filter(mobile_number='+919000000009').exists())

    def test_international_guest_needs_mobile_or_email(self):
        self.client.force_login(self.user)
        url = reverse('reception:desk_checkin_details')
        base = dict(guest_type='international', nationality='France')

        response = self.client.post(url, self._desk_details_payload(mobile_number='', email='', **base))
        self.assertEqual(response.status_code, 200)
        self.assertIn('email', response.context['form'].errors)

        response = self.client.post(url, self._desk_details_payload(name='Email Only', mobile_number='', email='solo@example.com', **base))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Guest.objects.get(email='solo@example.com').mobile_number, '')

        response = self.client.post(url, self._desk_details_payload(name='Phone Only', mobile_number='+33123456789', email='', **base))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Guest.objects.filter(mobile_number='+33123456789', email='').exists())

        # A second email-only guest must not be merged into the first.
        self.client.post(url, self._desk_details_payload(name='Other Person', mobile_number='', email='other@example.com', **base))
        self.assertEqual(Guest.objects.get(email='solo@example.com').name, 'Email Only')

    def test_national_guest_still_requires_mobile(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('reception:desk_checkin_details'),
            self._desk_details_payload(mobile_number='', email='a@b.com'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('mobile_number', response.context['form'].errors)

    def test_national_guest_email_is_optional_and_saved_when_given(self):
        self.client.force_login(self.user)
        self.client.post(reverse('reception:desk_checkin_details'), self._desk_details_payload(email=''))
        self.assertEqual(Guest.objects.get(mobile_number='+919000000009').email, '')
        self.client.post(reverse('reception:desk_checkin_details'), self._desk_details_payload(email='a@b.com'))
        self.assertEqual(Guest.objects.filter(mobile_number='+919000000009').latest('updated_at').email, 'a@b.com')

    def test_national_toggle_forces_indian_nationality(self):
        self.client.force_login(self.user)
        self.client.post(
            reverse('reception:desk_checkin_details'),
            self._desk_details_payload(guest_type='national', nationality='France'),
        )
        guest = Guest.objects.get(mobile_number='+919000000009')
        self.assertEqual(guest.nationality, 'India')
        self.assertFalse(guest.is_foreign_national)

    def test_phone_upload_link_saves_requested_document_type(self):
        self._submit_details()
        self.foreign_session.refresh_from_db()
        self.client.force_login(self.user)
        response = self.client.post(
            reverse('reception:start_phone_upload', args=[self.foreign_session.pk]),
            {'document_type': GuestDocument.DocumentType.VISA_PAGE},
        )
        token = response.json()['token']

        phone = self.client_class()
        capture_url = reverse('desk_upload:capture', args=[token])
        self.assertContains(phone.get(capture_url), 'Visa page')
        response = phone.post(capture_url, {
            'file': SimpleUploadedFile('visa.jpg', _valid_image_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(response.status_code, 200)
        document = self.foreign_session.documents.get()
        self.assertEqual(document.document_type, GuestDocument.DocumentType.VISA_PAGE)

        status = self.client.get(
            reverse('reception:phone_upload_status', args=[self.foreign_session.pk]), {'token': token},
        )
        self.assertTrue(status.json()['uploaded'])
        page = self.client.get(reverse('reception:desk_checkin_travel', args=[self.foreign_session.pk]))
        self.assertContains(page, 'using Phone')
        self.assertTrue(page.context['has_visa_doc'])

    def test_one_phone_link_uploads_passport_and_visa(self):
        self._submit_details()
        self.foreign_session.refresh_from_db()
        self.client.force_login(self.user)
        token = self.client.post(
            reverse('reception:start_phone_upload', args=[self.foreign_session.pk]),
            {'document_type': 'passport_visa'},
        ).json()['token']

        phone = self.client_class()
        capture_url = reverse('desk_upload:capture', args=[token])
        page = phone.get(capture_url)
        self.assertContains(page, 'Passport bio page')
        self.assertContains(page, 'Visa page')
        # Nothing attached: the link stays usable.
        self.assertEqual(phone.post(capture_url, {}).status_code, 200)
        self.assertFalse(self.foreign_session.documents.exists())

        phone.post(capture_url, {
            'passport_file': SimpleUploadedFile('p.jpg', _valid_image_bytes(), content_type='image/jpeg'),
            'visa_file': SimpleUploadedFile('v.jpg', _valid_image_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(
            set(self.foreign_session.documents.values_list('document_type', flat=True)),
            {GuestDocument.DocumentType.PASSPORT_BIO, GuestDocument.DocumentType.VISA_PAGE},
        )
        status = self.client.get(
            reverse('reception:phone_upload_status', args=[self.foreign_session.pk]), {'token': token},
        ).json()
        self.assertTrue(status['uploaded'] and status['has_passport_doc'] and status['has_visa_doc'])
        # Single use.
        self.assertEqual(phone.get(capture_url).status_code, 410)

    def test_domestic_id_upload_can_be_skipped(self):
        domestic = Guest.objects.create(
            name='Local Guest', mobile_number='+919000000003', address='Local address',
            nationality='India', gender=Guest.Gender.MALE, id_type='Aadhaar Card',
        )
        session = GuestCheckinSession.objects.create(
            mobile_number=domestic.mobile_number,
            otp_verified=True,
            property=self.property,
            guest=domestic,
            expires_at=GuestCheckinSession.new_expiry(),
            status=GuestCheckinSession.Status.DETAILS_SUBMITTED,
        )
        s = self.client.session
        s['guest_checkin_session_pk'] = session.pk
        s.save()
        response = self.client.post(reverse('guests:id_upload'), {})
        self.assertRedirects(response, reverse('guests:status'))
        session.refresh_from_db()
        self.assertEqual(session.status, GuestCheckinSession.Status.PENDING_RECEPTION)
        self.assertFalse(session.documents.exists())

    def test_foreign_document_upload_can_be_skipped(self):
        self._submit_details()
        self.foreign_session.refresh_from_db()
        guest = self.foreign_session.guest
        guest.date_of_birth = timezone.localdate() - timedelta(days=365 * 30)
        guest.save(update_fields=['date_of_birth'])
        stay = guest.stays.get()
        self._complete_travel_detail(guest, stay)

        response = self.client.post(reverse('guests:id_upload'), {})
        self.assertRedirects(response, reverse('guests:review'))
        response = self.client.post(reverse('guests:review'))
        self.assertRedirects(response, reverse('guests:status'))
        self.foreign_session.refresh_from_db()
        self.assertEqual(self.foreign_session.status, GuestCheckinSession.Status.PENDING_RECEPTION)
        self.assertFalse(self.foreign_session.documents.exists())

        result = approve_checkin(self.foreign_session, self.bed.pk, self.user, room_price=1000)
        self.assertEqual(result.status, GuestStay.Status.APPROVED)

    def test_c_form_pdf_view(self):
        self._submit_details()
        self.foreign_session.refresh_from_db()
        guest = self.foreign_session.guest
        stay = guest.stays.get()

        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:c_form_pdf', args=[stay.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.client.logout()

        self.client.login(username='other', password='pass12345')
        response = self.client.get(reverse('reception:c_form_pdf', args=[stay.pk]))
        self.assertEqual(response.status_code, 404)
        self.client.logout()

        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:c_form_pdf', args=[stay.pk]) + '?download=1')
        self.assertIn('attachment', response['Content-Disposition'])


class PassportScanTests(DormerPMSTestCase):
    """Optional AI-assisted passport scan entry point — provider calls always mocked."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.foreign_session = GuestCheckinSession.objects.create(
            mobile_number='+19995550002',
            otp_verified=True,
            property=self.property,
            expires_at=GuestCheckinSession.new_expiry(),
            status=GuestCheckinSession.Status.OTP_VERIFIED,
        )
        self.foreign_guest = Guest.objects.create(
            name='Jane Traveler',
            mobile_number='+19995550002',
            address='Abroad',
            nationality='United States',
            gender=Guest.Gender.FEMALE,
            id_type='Passport',
            id_number='Y7654321',
            is_foreign_national=True,
        )
        self.foreign_session.guest = self.foreign_guest
        self.foreign_session.save(update_fields=['guest'])
        s = self.client.session
        s['guest_checkin_session_pk'] = self.foreign_session.pk
        s.save()
        self.url = reverse('guests:travel_passport_scan')

    def _image(self):
        return SimpleUploadedFile('passport.jpg', _valid_image_bytes(), content_type='image/jpeg')

    def _full_result(self, **overrides):
        fields = {
            'full_name': FieldExtraction(value='Jane Traveler', confidence='high'),
            'date_of_birth': FieldExtraction(value='1992-02-02', confidence='high'),
            'nationality': FieldExtraction(value='United States', confidence='high'),
            'passport_number': FieldExtraction(value='Y7654321', confidence='high'),
            'passport_place_of_issue': FieldExtraction(value='Boston', confidence='high'),
            'passport_issue_date': FieldExtraction(value='2018-01-01', confidence='high'),
            'passport_expiry_date': FieldExtraction(value='2028-01-01', confidence='high'),
        }
        fields.update(overrides)
        return PassportScanResult(success=True, fields=fields, mrz_validated=False)

    @patch('guests.views.extract_passport_data')
    def test_successful_extraction_prefills_and_creates_document(self, mock_extract):
        mock_extract.return_value = self._full_result()
        response = self.client.post(self.url, {'image': self._image()})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['fields']['passport_number']['value'], 'Y7654321')
        self.assertIsNotNone(data['document_id'])
        document = GuestDocument.objects.get(pk=data['document_id'])
        self.assertEqual(document.document_type, GuestDocument.DocumentType.PASSPORT_BIO)

    @patch('guests.views.extract_passport_data')
    def test_incomplete_extraction_flags_missing_fields(self, mock_extract):
        result = self._full_result(passport_expiry_date=FieldExtraction(value='', confidence='low'))
        mock_extract.return_value = result
        response = self.client.post(self.url, {'image': self._image()})
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['fields']['passport_expiry_date']['value'], '')
        self.assertEqual(data['fields']['passport_expiry_date']['confidence'], 'low')
        self.assertEqual(data['fields']['passport_number']['value'], 'Y7654321')

    @patch('guests.views.extract_passport_data')
    def test_invalid_ai_response_falls_back_gracefully(self, mock_extract):
        mock_extract.return_value = PassportScanResult(success=False, error='Could not read the passport photo.')
        response = self.client.post(self.url, {'image': self._image()})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data['success'])
        self.assertFalse(GuestDocument.objects.filter(guest=self.foreign_guest).exists())

    @patch('guests.views.extract_passport_data')
    def test_ai_timeout_or_error_falls_back(self, mock_extract):
        mock_extract.return_value = PassportScanResult(success=False, error='Could not read the passport photo. Please try again or enter details manually.')
        response = self.client.post(self.url, {'image': self._image()})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['success'])

    def test_manual_fallback_works_without_scan(self):
        stay = GuestStay.objects.create(
            guest=self.foreign_guest, property=self.property, session=self.foreign_session,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=2),
            guest_count=1, purpose_of_visit='Tourism',
        )
        response = self.client.post(reverse('guests:travel_passport'), {
            'date_of_birth': '1992-02-02',
            'passport_number': 'Y7654321',
            'passport_place_of_issue': 'Boston',
            'passport_issue_date': (timezone.localdate() - timedelta(days=200)).isoformat(),
            'passport_expiry_date': (stay.checkout_date + timedelta(days=300)).isoformat(),
        })
        self.assertRedirects(response, reverse('guests:travel_visa'))
        self.assertTrue(GuestTravelDetail.objects.filter(stay=stay, passport_number='Y7654321').exists())

    @patch('guests.views.extract_passport_data')
    def test_field_editing_after_extraction_is_respected(self, mock_extract):
        stay = GuestStay.objects.create(
            guest=self.foreign_guest, property=self.property, session=self.foreign_session,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=2),
            guest_count=1, purpose_of_visit='Tourism',
        )
        mock_extract.return_value = self._full_result()
        self.client.post(self.url, {'image': self._image()})  # scan returns Y7654321

        response = self.client.post(reverse('guests:travel_passport'), {
            'date_of_birth': '1992-02-02',
            'passport_number': 'Z1112223',  # guest edits it before confirming
            'passport_place_of_issue': 'Boston',
            'passport_issue_date': (timezone.localdate() - timedelta(days=200)).isoformat(),
            'passport_expiry_date': (stay.checkout_date + timedelta(days=300)).isoformat(),
        })
        travel_detail = GuestTravelDetail.objects.get(stay=stay)
        self.assertEqual(travel_detail.passport_number, 'Z1112223')

    @patch('guests.views.extract_passport_data')
    def test_passport_scan_tenant_isolation(self, mock_extract):
        mock_extract.return_value = self._full_result()
        session = self.client.session
        del session['guest_checkin_session_pk']
        session.save()
        response = self.client.post(self.url, {'image': self._image()})
        self.assertEqual(response.status_code, 400)
        mock_extract.assert_not_called()

    @patch('guests.views.extract_passport_data')
    def test_passport_scan_rate_limit(self, mock_extract):
        mock_extract.return_value = self._full_result()
        for _ in range(5):
            response = self.client.post(self.url, {'image': self._image()})
            self.assertEqual(response.status_code, 200)
        response = self.client.post(self.url, {'image': self._image()})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(mock_extract.call_count, 5)

    @patch('guests.views.extract_passport_data')
    def test_sensitive_data_not_logged(self, mock_extract):
        mock_extract.return_value = self._full_result()
        self.client.post(self.url, {'image': self._image()})
        log = AuditLog.objects.filter(action='guest.passport_scan_attempted').latest('created_at')
        serialized = str(log.metadata)
        self.assertNotIn('Y7654321', serialized)
        self.assertNotIn('1992-02-02', serialized)
        self.assertIn('passport_number', serialized)


class GuestProfileFormIIIBadgeTests(DormerPMSTestCase):
    """Foreign Guest badge + International Guest/Form III section on the guest profile."""

    def _make_foreign_guest(self, property_obj, nationality='United States', mobile='+19995551234'):
        return Guest.objects.create(
            name='Alex Foreign',
            mobile_number=mobile,
            address='Abroad',
            nationality=nationality,
            gender=Guest.Gender.MALE,
            id_type='Passport',
            id_number='F1234567',
            is_foreign_national=True,
            date_of_birth=timezone.localdate() - timedelta(days=365 * 28),
        )

    def _make_stay(self, guest, property_obj, bed=None):
        session = GuestCheckinSession.objects.create(
            mobile_number=guest.mobile_number,
            otp_verified=True,
            guest=guest,
            property=property_obj,
            expires_at=GuestCheckinSession.new_expiry(),
            status=GuestCheckinSession.Status.PENDING_RECEPTION,
        )
        return GuestStay.objects.create(
            guest=guest, property=property_obj, session=session, bed=bed,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=2),
            guest_count=1, purpose_of_visit='Tourism',
        ), session

    def _complete_travel_detail(self, guest, stay, session, **overrides):
        defaults = dict(
            guest=guest, session=session, stay=stay, property=stay.property,
            passport_number='F1234567', passport_place_of_issue='Boston',
            passport_issue_date=timezone.localdate() - timedelta(days=300),
            passport_expiry_date=stay.checkout_date + timedelta(days=400),
            visa_number='V1112223', visa_issue_date=timezone.localdate() - timedelta(days=10),
            visa_expiry_date=stay.checkout_date + timedelta(days=10),
            visa_type='Tourist', visa_place_of_issue='New Delhi',
            arrived_from='Dubai', date_of_arrival_in_india=timezone.localdate(),
            purpose_of_visit_c_form='leisure_holiday',
        )
        defaults.update(overrides)
        return GuestTravelDetail.objects.create(**defaults)

    def _add_documents(self, guest, session):
        for doc_type in (GuestDocument.DocumentType.PASSPORT_BIO, GuestDocument.DocumentType.VISA_PAGE):
            GuestDocument.objects.create(
                guest=guest, session=session, property=session.property, document_type=doc_type,
                file=SimpleUploadedFile('doc.jpg', _valid_image_bytes(), content_type='image/jpeg'),
                original_filename='doc.jpg', content_type='image/jpeg', file_size=10,
            )

    def test_foreign_guest_shows_badge_and_complete_status(self):
        guest = self._make_foreign_guest(self.property)
        stay, session = self._make_stay(guest, self.property, bed=self.bed)
        self._complete_travel_detail(guest, stay, session)
        self._add_documents(guest, session)

        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:guest_profile', args=[guest.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Foreign Guest')
        self.assertContains(response, 'International Guest / Form III')
        self.assertContains(response, 'Complete')
        self.assertContains(response, 'View Form III')
        self.assertContains(response, 'Download Form III')

    def test_domestic_guest_shows_no_badge_or_section(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:guest_profile', args=[self.guest.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Foreign Guest')
        self.assertNotContains(response, 'International Guest / Form III')

    def test_incomplete_foreign_guest_shows_missing_fields_not_view_download(self):
        guest = self._make_foreign_guest(self.property, mobile='+19995551235')
        stay, session = self._make_stay(guest, self.property, bed=self.bed)
        self._complete_travel_detail(guest, stay, session, visa_number='', visa_issue_date=None, visa_expiry_date=None, visa_type='')

        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:guest_profile', args=[guest.pk]))
        self.assertContains(response, 'Incomplete')
        self.assertContains(response, 'Visa number')
        self.assertNotContains(response, 'View Form III')
        self.assertNotContains(response, 'Download Form III')

    def test_exempt_nationality_shows_not_required_and_no_badge(self):
        guest = self._make_foreign_guest(self.property, nationality='Nepal', mobile='+19995551236')
        self._make_stay(guest, self.property, bed=self.bed)
        self.assertFalse(guest.requires_c_form)

        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:guest_profile', args=[guest.pk]))
        self.assertNotContains(response, 'Foreign Guest')
        self.assertContains(response, 'International Guest / Form III')
        self.assertContains(response, 'Not required')

    def test_cross_property_guest_profile_returns_404(self):
        guest = self._make_foreign_guest(self.other_property, mobile='+19995551237')
        other_bed_room = self.mixed_room  # irrelevant; stay ties guest to other_property via property field
        GuestStay.objects.create(
            guest=guest, property=self.other_property,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=1),
            guest_count=1, purpose_of_visit='Tourism',
        )
        self.client.login(username='reception', password='pass12345')  # scoped to self.property
        response = self.client.get(reverse('reception:guest_profile', args=[guest.pk]))
        self.assertEqual(response.status_code, 404)

    def test_cross_property_c_form_pdf_returns_404(self):
        guest = self._make_foreign_guest(self.other_property, mobile='+19995551238')
        stay, session = self._make_stay(guest, self.other_property)
        self._complete_travel_detail(guest, stay, session)

        self.client.login(username='reception', password='pass12345')  # scoped to self.property
        response = self.client.get(reverse('reception:c_form_pdf', args=[stay.pk]))
        self.assertEqual(response.status_code, 404)

    def test_unauthenticated_access_denied(self):
        guest = self._make_foreign_guest(self.property, mobile='+19995551239')
        response = self.client.get(reverse('reception:guest_profile', args=[guest.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login', response.url)

    def test_view_and_download_form_iii_from_profile(self):
        guest = self._make_foreign_guest(self.property, mobile='+19995551240')
        stay, session = self._make_stay(guest, self.property, bed=self.bed)
        self._complete_travel_detail(guest, stay, session)

        self.client.login(username='reception', password='pass12345')
        view_response = self.client.get(reverse('reception:c_form_pdf', args=[stay.pk]))
        self.assertEqual(view_response.status_code, 200)
        self.assertEqual(view_response['Content-Type'], 'application/pdf')

        download_response = self.client.get(reverse('reception:c_form_pdf', args=[stay.pk]) + '?download=1')
        self.assertIn('attachment', download_response['Content-Disposition'])



class DeskCheckinTests(DormerPMSTestCase):
    """Reception desk check-in fallback for guests who can't complete the
    QR self check-in. Deliberately exercises this through the *existing*
    reception:checkin_detail / upload_document / capture_live_photo /
    approve endpoints wherever the QR flow already reaches them, rather
    than re-testing document/photo/approval logic that's already covered
    elsewhere in this file — the point of this feature is that it's the
    same pipeline, not a parallel one.
    """

    def setUp(self):
        super().setUp()
        self.client.login(username='reception', password='pass12345')

    def _details_payload(self, **overrides):
        payload = {
            'name': 'Walkin Guest',
            'mobile_number': '9812345670',
            'address': '221B Baker Street',
            'nationality': 'India',
            'email': 'guest@example.com',
            'gender': Guest.Gender.MALE,
            'id_type': 'Aadhaar Card',
            'id_number': 'AADHAAR001',
            'check_in_date': timezone.localdate().isoformat(),
            'checkout_date': (timezone.localdate() + timedelta(days=2)).isoformat(),
            'guest_count': 1,
            'purpose_of_visit': 'Tourism',
            'room_preference': '',
        }
        payload.update(overrides)
        return payload

    # ---- Permissions -------------------------------------------------

    def test_unauthorized_role_cannot_search(self):
        other = get_user_model().objects.create_user(username='acct-desk', password='pass12345')
        other.staff_profile.property = self.property
        other.staff_profile.role = StaffProfile.Role.ACCOUNTANT
        other.staff_profile.save()
        self.client.logout()
        self.client.login(username='acct-desk', password='pass12345')
        self.assertEqual(self.client.get(reverse('reception:start_desk_checkin')).status_code, 403)

    def test_unauthorized_role_cannot_submit_details(self):
        other = get_user_model().objects.create_user(username='acct-desk2', password='pass12345')
        other.staff_profile.property = self.property
        other.staff_profile.role = StaffProfile.Role.ACCOUNTANT
        other.staff_profile.save()
        self.client.logout()
        self.client.login(username='acct-desk2', password='pass12345')
        response = self.client.post(reverse('reception:desk_checkin_details'), self._details_payload())
        self.assertEqual(response.status_code, 403)
        self.assertFalse(GuestCheckinSession.objects.filter(mobile_number='9812345670').exists())

    def test_unauthenticated_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(reverse('reception:start_desk_checkin'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login', response.url)

    # ---- Search --------------------------------------------------------

    def test_search_finds_existing_guest_by_mobile(self):
        response = self.client.get(reverse('reception:start_desk_checkin'), {'q': self.guest.mobile_number})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.guest.name)

    def test_search_finds_existing_guest_by_name(self):
        response = self.client.get(reverse('reception:start_desk_checkin'), {'q': 'Asha'})
        self.assertContains(response, self.guest.mobile_number)

    def test_search_finds_existing_guest_by_id_number(self):
        response = self.client.get(reverse('reception:start_desk_checkin'), {'q': 'P123'})
        self.assertContains(response, self.guest.name)

    def test_search_is_scoped_to_property(self):
        other_guest = Guest.objects.create(
            name='Other Property Guest', mobile_number='9111111111', address='x',
            nationality='India', id_type='Passport', id_number='OTHERP1',
        )
        GuestStay.objects.create(
            guest=other_guest, property=self.other_property,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=1),
            purpose_of_visit='Tourism', status=GuestStay.Status.CHECKED_OUT,
        )
        response = self.client.get(reverse('reception:start_desk_checkin'), {'q': 'Other Property Guest'})
        # The query itself is legitimately echoed back into the search box
        # and the "no matches" copy — assert on the guest's own data (which
        # would only appear inside an actual result row) instead of the
        # search term.
        self.assertEqual(list(response.context['guests']), [])
        self.assertNotContains(response, '9111111111')

    def test_empty_search_shows_no_results_but_renders(self):
        response = self.client.get(reverse('reception:start_desk_checkin'))
        self.assertEqual(response.status_code, 200)

    # ---- Guest details / session creation ------------------------------

    def test_selecting_existing_guest_prefills_the_form(self):
        response = self.client.get(reverse('reception:desk_checkin_details'), {'guest_id': self.guest.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['form'].initial['mobile_number'], self.guest.mobile_number)
        self.assertEqual(response.context['existing_guest'], self.guest)

    def test_new_guest_creates_session_marked_as_reception_desk(self):
        response = self.client.post(reverse('reception:desk_checkin_details'), self._details_payload())
        session = GuestCheckinSession.objects.get(mobile_number='9812345670')
        self.assertRedirects(response, reverse('reception:checkin_detail', args=[session.pk]) + '?bed=1')
        self.assertEqual(session.checkin_source, GuestCheckinSession.CheckinSource.RECEPTION_DESK)
        self.assertEqual(session.created_by, self.user)
        self.assertTrue(session.otp_verified)
        # Domestic guests land straight in the pending-reception queue —
        # unlike the QR flow, there's no separate "upload ID" screen before
        # this; the ID/photo are added on the very next (existing) page.
        self.assertEqual(session.status, GuestCheckinSession.Status.PENDING_RECEPTION)

        stay = session.stay
        self.assertEqual(stay.checkin_source, GuestCheckinSession.CheckinSource.RECEPTION_DESK)
        self.assertEqual(stay.guest.name, 'Walkin Guest')

    def test_returning_guest_profile_is_updated_not_duplicated(self):
        original_guest_count = Guest.objects.count()
        response = self.client.post(reverse('reception:desk_checkin_details'), self._details_payload(
            name='Asha Kumar Updated',
            mobile_number=self.guest.mobile_number,
            id_number=self.guest.id_number,
        ))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Guest.objects.count(), original_guest_count)
        self.guest.refresh_from_db()
        self.assertEqual(self.guest.name, 'Asha Kumar Updated')

    def test_desk_checkin_writes_an_audit_trail_entry(self):
        self.client.post(reverse('reception:desk_checkin_details'), self._details_payload())
        entry = AuditLog.objects.get(action='checkin.desk_initiated')
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.property, self.property)
        self.assertTrue(entry.metadata['guest_id'])

    def test_checkout_must_be_after_checkin(self):
        response = self.client.post(reverse('reception:desk_checkin_details'), self._details_payload(
            checkout_date=timezone.localdate().isoformat(),
        ))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(GuestCheckinSession.objects.filter(mobile_number='9812345670').exists())

    def test_reserved_booking_prefills_dates_and_links_stay(self):
        booking = Booking.objects.create(
            property=self.property, guest=self.guest,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=3),
            guest_count=2, status=Booking.Status.RESERVED,
        )
        get_response = self.client.get(reverse('reception:desk_checkin_details'), {'booking_id': booking.pk})
        self.assertEqual(get_response.context['form'].initial['checkout_date'], booking.checkout_date)

        response = self.client.post(reverse('reception:desk_checkin_details'), self._details_payload(
            mobile_number=self.guest.mobile_number,
            id_number=self.guest.id_number,
            check_in_date=booking.check_in_date.isoformat(),
            checkout_date=booking.checkout_date.isoformat(),
            booking_id=str(booking.pk),
        ))
        session = GuestCheckinSession.objects.filter(guest=self.guest).exclude(pk=self.session.pk).latest('created_at')
        self.assertEqual(session.booking_id, booking.pk)
        self.assertEqual(session.stay.booking_id, booking.pk)

    # ---- Full domestic desk check-in, through the *existing* endpoints -

    def test_domestic_desk_checkin_reaches_approved_stay_via_existing_endpoints(self):
        self.client.post(reverse('reception:desk_checkin_details'), self._details_payload())
        session = GuestCheckinSession.objects.get(mobile_number='9812345670')

        # ID upload — the same reception:upload_document endpoint the QR
        # flow's fallback already uses; unchanged by this feature.
        upload_response = self.client.post(
            reverse('reception:upload_document', args=[session.pk]),
            {'file': SimpleUploadedFile('id.jpg', _valid_image_bytes(), content_type='image/jpeg')},
        )
        self.assertRedirects(upload_response, reverse('reception:checkin_detail', args=[session.pk]))
        self.assertTrue(session.documents.exists())

        # Live photo — same reception:capture_live_photo endpoint.
        b64 = base64.b64encode(_valid_image_bytes()).decode()
        photo_response = self.client.post(
            reverse('reception:capture_live_photo', args=[session.pk]),
            {'image_data': f'data:image/jpeg;base64,{b64}'},
        )
        self.assertEqual(photo_response.json()['ok'], True)

        # Approve — same reception:approve endpoint / services.approve_checkin.
        approve_response = self.client.post(reverse('reception:approve', args=[session.pk]), {
            'booking_source': GuestCheckinSession.BookingSource.WALK_IN,
            'booking_source_other': '',
            'room_price': '500',
            'bed': self.bed.pk,
            'payment_status': GuestStay.PaymentStatus.UNPAID,
            'notes': '',
        })
        self.assertRedirects(approve_response, reverse('reception:dashboard'))

        stay = session.stay
        stay.refresh_from_db()
        self.bed.refresh_from_db()
        self.assertEqual(stay.status, GuestStay.Status.APPROVED)
        self.assertEqual(stay.bed, self.bed)
        self.assertEqual(stay.receptionist, self.user)
        self.assertEqual(stay.checkin_source, GuestCheckinSession.CheckinSource.RECEPTION_DESK)
        self.assertEqual(self.bed.status, Bed.Status.OCCUPIED)
        self.assertTrue(AuditLog.objects.filter(action='checkin.approved', property=self.property).exists())

    def test_group_desk_checkin_requires_one_bed_per_guest(self):
        bed2 = Bed.objects.create(room=self.mixed_room, label='B')
        bed3 = Bed.objects.create(room=self.mixed_room, label='C')
        self.client.post(reverse('reception:desk_checkin_details'), self._details_payload(guest_count=3))
        session = GuestCheckinSession.objects.get(mobile_number='9812345670')
        self.client.post(
            reverse('reception:upload_document', args=[session.pk]),
            {'file': SimpleUploadedFile('id.jpg', _valid_image_bytes(), content_type='image/jpeg')},
        )
        b64 = base64.b64encode(_valid_image_bytes()).decode()
        self.client.post(
            reverse('reception:capture_live_photo', args=[session.pk]),
            {'image_data': f'data:image/jpeg;base64,{b64}'},
        )

        # Picking only the primary bed for a 3-guest party is rejected.
        short_response = self.client.post(reverse('reception:approve', args=[session.pk]), {
            'booking_source': GuestCheckinSession.BookingSource.WALK_IN,
            'booking_source_other': '',
            'room_price': '500',
            'bed': self.bed.pk,
            'payment_status': GuestStay.PaymentStatus.UNPAID,
            'notes': '',
        }, follow=True)
        messages = [str(m) for m in short_response.context['messages']]
        self.assertTrue(any('3 guest' in m for m in messages), messages)
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.AVAILABLE)

        # Picking a bed per guest succeeds and occupies all three.
        approve_response = self.client.post(reverse('reception:approve', args=[session.pk]), {
            'booking_source': GuestCheckinSession.BookingSource.WALK_IN,
            'booking_source_other': '',
            'room_price': '500',
            'bed': self.bed.pk,
            'extra_beds': [bed2.pk, bed3.pk],
            'payment_status': GuestStay.PaymentStatus.UNPAID,
            'notes': '',
        })
        self.assertRedirects(approve_response, reverse('reception:dashboard'))
        stay = session.stay
        self.bed.refresh_from_db()
        bed2.refresh_from_db()
        bed3.refresh_from_db()
        self.assertEqual(stay.bed, self.bed)
        self.assertEqual(set(stay.extra_beds.values_list('pk', flat=True)), {bed2.pk, bed3.pk})
        self.assertEqual(self.bed.status, Bed.Status.OCCUPIED)
        self.assertEqual(bed2.status, Bed.Status.OCCUPIED)
        self.assertEqual(bed3.status, Bed.Status.OCCUPIED)

    def test_approve_error_names_the_actual_invalid_field_not_the_bed(self):
        # A walk-in approval missing room_price fails ApprovalForm.clean()
        # on room_price, not on bed — the flashed message must say so
        # instead of blaming bed selection (which was perfectly valid).
        self.client.post(reverse('reception:desk_checkin_details'), self._details_payload())
        session = GuestCheckinSession.objects.get(mobile_number='9812345670')
        self.client.post(
            reverse('reception:upload_document', args=[session.pk]),
            {'file': SimpleUploadedFile('id.jpg', _valid_image_bytes(), content_type='image/jpeg')},
        )
        b64 = base64.b64encode(_valid_image_bytes()).decode()
        self.client.post(
            reverse('reception:capture_live_photo', args=[session.pk]),
            {'image_data': f'data:image/jpeg;base64,{b64}'},
        )
        response = self.client.post(reverse('reception:approve', args=[session.pk]), {
            'booking_source': GuestCheckinSession.BookingSource.WALK_IN,
            'booking_source_other': '',
            'bed': self.bed.pk,
            'payment_status': GuestStay.PaymentStatus.UNPAID,
            'notes': '',
        }, follow=True)
        messages = [str(m) for m in response.context['messages']]
        self.assertTrue(any('room price' in m.lower() for m in messages), messages)
        self.assertFalse(any('valid available bed' in m.lower() for m in messages), messages)
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.AVAILABLE)

    # ---- Foreign guest — same Form C gate as the QR flow ----------------

    def test_foreign_guest_desk_checkin_redirects_to_travel_details(self):
        response = self.client.post(reverse('reception:desk_checkin_details'), self._details_payload(
            mobile_number='9812345671', id_number='PASSPORT-DESK-1',
            nationality='United States', id_type='Passport',
        ))
        session = GuestCheckinSession.objects.get(mobile_number='9812345671')
        self.assertRedirects(response, reverse('reception:desk_checkin_travel', args=[session.pk]))
        self.assertTrue(session.guest.is_foreign_national)
        self.assertTrue(session.guest.requires_c_form)

    def test_domestic_session_cannot_reach_travel_details_view(self):
        response = self.client.get(reverse('reception:desk_checkin_travel', args=[self.session.pk]))
        self.assertRedirects(response, reverse('reception:checkin_detail', args=[self.session.pk]))

    def test_foreign_guest_full_desk_checkin_matches_c_form_gate(self):
        self.client.post(reverse('reception:desk_checkin_details'), self._details_payload(
            mobile_number='9812345672', id_number='PASSPORT-DESK-2',
            nationality='United States', id_type='Passport',
        ))
        session = GuestCheckinSession.objects.get(mobile_number='9812345672')
        stay = session.stay

        # Not complete yet — approve_checkin (reused, unmodified) must
        # still refuse this exactly as it does for an incomplete QR guest.
        self.assertFalse(validate_c_form_completeness(session)[0])
        with self.assertRaises(ValidationError):
            from .services import approve_checkin
            approve_checkin(session, self.bed.pk, self.user)

        checkout = stay.checkout_date
        response = self.client.post(reverse('reception:desk_checkin_travel', args=[session.pk]), {
            'passport-date_of_birth': '1990-05-01',
            'passport-passport_number': 'X1234567',
            'passport-passport_place_of_issue': 'New York',
            'passport-passport_issue_date': (timezone.localdate() - timedelta(days=300)).isoformat(),
            'passport-passport_expiry_date': (checkout + timedelta(days=400)).isoformat(),
            'visa-visa_number': 'V9988776',
            'visa-visa_issue_date': (timezone.localdate() - timedelta(days=10)).isoformat(),
            'visa-visa_expiry_date': (checkout + timedelta(days=10)).isoformat(),
            'visa-visa_type': 'Tourist',
            'visa-visa_place_of_issue': 'New Delhi',
            'address-arrived_from': 'Dubai',
            'address-date_of_arrival_in_india': timezone.localdate().isoformat(),
            'address-purpose_of_visit_c_form': 'leisure_holiday',
            'address-next_destination': '',
            'address-india_reference_address': '',
            'documents-passport_file': SimpleUploadedFile('passport.jpg', _valid_image_bytes(), content_type='image/jpeg'),
            'documents-visa_file': SimpleUploadedFile('visa.jpg', _valid_image_bytes(), content_type='image/jpeg'),
        })
        self.assertRedirects(response, reverse('reception:checkin_detail', args=[session.pk]) + '?bed=1')

        session.refresh_from_db()
        self.assertEqual(session.status, GuestCheckinSession.Status.PENDING_RECEPTION)
        self.assertTrue(session.documents.filter(document_type=GuestDocument.DocumentType.PASSPORT_BIO).exists())
        self.assertTrue(session.documents.filter(document_type=GuestDocument.DocumentType.VISA_PAGE).exists())
        is_complete, missing = validate_c_form_completeness(session)
        self.assertTrue(is_complete, missing)

        # Live photo, then approve — identical downstream path to the
        # domestic case and to the QR-originated foreign guest tests above.
        b64 = base64.b64encode(_valid_image_bytes()).decode()
        self.client.post(
            reverse('reception:capture_live_photo', args=[session.pk]),
            {'image_data': f'data:image/jpeg;base64,{b64}'},
        )
        approve_response = self.client.post(reverse('reception:approve', args=[session.pk]), {
            'booking_source': GuestCheckinSession.BookingSource.WALK_IN,
            'booking_source_other': '',
            'room_price': '600',
            'bed': self.female_bed.pk if session.guest.gender == Guest.Gender.FEMALE else self.bed.pk,
            'payment_status': GuestStay.PaymentStatus.UNPAID,
            'notes': '',
        })
        self.assertRedirects(approve_response, reverse('reception:dashboard'))
        stay.refresh_from_db()
        self.assertEqual(stay.status, GuestStay.Status.APPROVED)
        self.assertEqual(stay.checkin_source, GuestCheckinSession.CheckinSource.RECEPTION_DESK)


class QrFlowUncahngedByDeskCheckinTests(DormerPMSTestCase):
    """Guards that adding desk check-in didn't touch the guest-facing QR
    pipeline's own defaults/behavior."""

    def test_qr_originated_session_defaults_to_guest_qr_source(self):
        response = self.client.post(reverse('qr:start', kwargs={'property_code': self.property.code}), {
            'mobile_number': '9900011122',
        })
        self.assertEqual(response.status_code, 302)
        session = GuestCheckinSession.objects.get(mobile_number='+919900011122')
        self.assertEqual(session.checkin_source, GuestCheckinSession.CheckinSource.GUEST_QR)
        self.assertIsNone(session.created_by)


class GuestTicketTests(DormerPMSTestCase):
    def test_every_guest_gets_a_unique_readable_ticket(self):
        from .models import TICKET_ALPHABET
        other = Guest.objects.create(
            name='Ravi', mobile_number='8888888888', address='x', nationality='Indian',
            gender=Guest.Gender.MALE, id_type='Passport', id_number='R1',
        )
        self.assertEqual(len(self.guest.ticket_code), 6)
        self.assertTrue(set(self.guest.ticket_code) <= set(TICKET_ALPHABET))
        self.assertNotEqual(self.guest.ticket_code, other.ticket_code)
        code = other.ticket_code
        other.name = 'Ravi K'
        other.save()
        other.refresh_from_db()
        self.assertEqual(other.ticket_code, code)

    def test_guest_register_shows_and_searches_by_ticket(self):
        self.client.login(username='reception', password='pass12345')
        code = self.guest.ticket_code
        loose = f'#{code[:3].lower()}-{code[3:].lower()}'
        response = self.client.get(reverse('reception:guest_register'), {'q': loose})
        self.assertContains(response, 'Guest Ticket')
        self.assertContains(response, code)
        self.assertIn(self.guest, list(response.context['guests']))

    def test_sidebar_links_to_guest_pos(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.get(reverse('reception:guest_register'))
        self.assertContains(response, 'title="Guest POS"')


class CheckinPaymentAtApprovalTests(DormerPMSTestCase):
    """Marking a stay Paid / Partial at check-in records real money, so the
    stay's bill and its payment status always agree."""

    def _approve(self, **kwargs):
        approve_checkin(self.session, self.bed.pk, self.user, room_price=1000, **kwargs)
        self.stay.refresh_from_db()

    def test_paid_records_the_full_room_charge_and_clears_the_balance(self):
        from finance.models import Payment
        from .billing import build_folio
        from inventory.models import GuestPurchase

        self._approve(payment_status=GuestStay.PaymentStatus.PAID, payment_method='upi')

        payment = Payment.objects.get(stay=self.stay)
        self.assertEqual(payment.amount, self.stay.room_charge_total)
        self.assertEqual(payment.method, Payment.Method.UPI)
        self.assertEqual(payment.reference, 'Collected at check-in')
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.PAID)
        folio = build_folio(self.stay, purchase_statuses=[GuestPurchase.PaymentStatus.PENDING])
        self.assertEqual(folio['balance_due'], 0)

    def test_paid_with_a_smaller_amount_becomes_partial(self):
        self._approve(payment_status=GuestStay.PaymentStatus.PAID, amount_paid=400)
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.PARTIAL)
        self.assertEqual(self.stay.payments.get().amount, 400)

    def test_partial_needs_an_amount(self):
        with self.assertRaises(ValidationError):
            self._approve(payment_status=GuestStay.PaymentStatus.PARTIAL)

    def test_unpaid_records_nothing(self):
        self._approve(payment_status=GuestStay.PaymentStatus.UNPAID, amount_paid=500)
        self.assertFalse(self.stay.payments.exists())
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.UNPAID)

    def test_approve_view_passes_amount_and_method_through(self):
        self.client.login(username='reception', password='pass12345')
        response = self.client.post(reverse('reception:approve', args=[self.session.pk]), {
            'booking_source': GuestCheckinSession.BookingSource.WALK_IN,
            'booking_source_other': '',
            'room_price': '1000',
            'bed': self.bed.pk,
            'payment_status': GuestStay.PaymentStatus.PARTIAL,
            'amount_paid': '250',
            'payment_method': 'card',
            'notes': '',
        })
        self.assertRedirects(response, reverse('reception:dashboard'))
        self.stay.refresh_from_db()
        payment = self.stay.payments.get()
        self.assertEqual(payment.amount, 250)
        self.assertEqual(payment.method, 'card')
        self.assertEqual(self.stay.payment_status, GuestStay.PaymentStatus.PARTIAL)
