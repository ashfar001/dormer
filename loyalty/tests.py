from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.auth.models import Permission
from django.core.cache import cache as django_cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from finance.models import Payment
from guests.models import Guest, GuestCheckinSession, GuestStay
from properties.models import Bed, Property, Room

from . import otp as otp_module
from . import services
from .forms import OtpVerifyForm
from .models import CouponRedemption, LoyaltyBookingSourceRule, LoyaltyDiscountTier


def grant_redeem_permission(user):
    permission = Permission.objects.get(
        codename='can_redeem_discount',
        content_type=ContentType.objects.get_for_model(CouponRedemption),
    )
    user.user_permissions.add(permission)


class LoyaltyEligibilityTests(TestCase):
    def test_tier_with_no_threshold_never_qualifies(self):
        tier = LoyaltyDiscountTier.objects.create(name='Broken', discount_percent=10)
        self.assertFalse(tier.guest_qualifies(stay_count=999, total_spend=Decimal('999999')))

    def test_inactive_tier_never_qualifies(self):
        tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=10, active=False)
        self.assertFalse(tier.guest_qualifies(stay_count=5, total_spend=Decimal('0')))

    def test_min_stays_threshold(self):
        tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=3, discount_percent=10)
        self.assertFalse(tier.guest_qualifies(stay_count=2, total_spend=Decimal('0')))
        self.assertTrue(tier.guest_qualifies(stay_count=3, total_spend=Decimal('0')))

    def test_min_spend_threshold(self):
        tier = LoyaltyDiscountTier.objects.create(name='Gold', min_spend=Decimal('5000'), discount_percent=15)
        self.assertFalse(tier.guest_qualifies(stay_count=0, total_spend=Decimal('4999.99')))
        self.assertTrue(tier.guest_qualifies(stay_count=0, total_spend=Decimal('5000')))

    def test_both_thresholds_set_requires_both(self):
        tier = LoyaltyDiscountTier.objects.create(
            name='Platinum', min_stays=5, min_spend=Decimal('10000'), discount_percent=20,
            condition=LoyaltyDiscountTier.Condition.BOTH,
        )
        self.assertFalse(tier.guest_qualifies(stay_count=5, total_spend=Decimal('999')))
        self.assertFalse(tier.guest_qualifies(stay_count=1, total_spend=Decimal('20000')))
        self.assertTrue(tier.guest_qualifies(stay_count=5, total_spend=Decimal('10000')))

    def test_either_condition_is_the_default_and_needs_only_one(self):
        tier = LoyaltyDiscountTier.objects.create(name='Gold', min_stays=5, min_spend=Decimal('10000'), discount_percent=15)
        self.assertEqual(tier.condition, LoyaltyDiscountTier.Condition.EITHER)
        self.assertTrue(tier.guest_qualifies(stay_count=5, total_spend=Decimal('0')))
        self.assertTrue(tier.guest_qualifies(stay_count=0, total_spend=Decimal('10000')))
        self.assertFalse(tier.guest_qualifies(stay_count=0, total_spend=Decimal('0')))

    def test_stays_only_condition_ignores_spend(self):
        tier = LoyaltyDiscountTier.objects.create(
            name='Stays Only', min_stays=3, min_spend=Decimal('999999'), discount_percent=10,
            condition=LoyaltyDiscountTier.Condition.STAYS,
        )
        self.assertTrue(tier.guest_qualifies(stay_count=3, total_spend=Decimal('0')))

    def test_best_tier_for_stats_picks_highest_qualifying_discount(self):
        LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=10)
        gold = LoyaltyDiscountTier.objects.create(name='Gold', min_stays=3, discount_percent=20)
        LoyaltyDiscountTier.objects.create(name='Platinum', min_stays=10, discount_percent=30)

        best = services.best_tier_for_stats(stay_count=5, total_spend=Decimal('0'))
        self.assertEqual(best, gold)

    def test_best_tier_for_stats_none_when_nothing_qualifies(self):
        LoyaltyDiscountTier.objects.create(name='Silver', min_stays=10, discount_percent=10)
        self.assertIsNone(services.best_tier_for_stats(stay_count=1, total_spend=Decimal('0')))


class LoyaltyGuestStatsTests(TestCase):
    """loyalty.services.guest_stats — the completed-stays-only rule."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='loyalty-stats-test')
        self.guest = Guest.objects.create(
            name='Stats Guest', mobile_number='9000000099', address='Addr',
            nationality='Indian', gender=Guest.Gender.MALE, id_type='Passport', id_number='PS1',
        )

    def _stay(self, status, days_ago=0):
        return GuestStay.objects.create(
            guest=self.guest, property=self.property,
            check_in_date=timezone.localdate() - timedelta(days=days_ago + 1),
            checkout_date=timezone.localdate() - timedelta(days=days_ago),
            guest_count=1, purpose_of_visit='Leisure', status=status,
        )

    def test_in_progress_stay_does_not_count_toward_stay_count(self):
        self._stay(GuestStay.Status.APPROVED)
        stay_count, _spend = services.guest_stats(self.guest)
        self.assertEqual(stay_count, 0)

    def test_rejected_pending_and_no_show_stays_do_not_count(self):
        self._stay(GuestStay.Status.REJECTED)
        self._stay(GuestStay.Status.PENDING)
        stay_count, _spend = services.guest_stats(self.guest)
        self.assertEqual(stay_count, 0)

    def test_checked_out_stays_count(self):
        self._stay(GuestStay.Status.CHECKED_OUT, days_ago=5)
        self._stay(GuestStay.Status.CHECKED_OUT, days_ago=2)
        stay_count, _spend = services.guest_stats(self.guest)
        self.assertEqual(stay_count, 2)

    def test_voided_payment_does_not_count_toward_spend(self):
        Payment.objects.create(property=self.property, guest=self.guest, amount=Decimal('500'), status=Payment.Status.VOID)
        Payment.objects.create(property=self.property, guest=self.guest, amount=Decimal('1000'), status=Payment.Status.COLLECTED)
        _stay_count, spend = services.guest_stats(self.guest)
        self.assertEqual(spend, Decimal('1000'))


class LoyaltyRedemptionFlowTests(TestCase):
    def setUp(self):
        django_cache.clear()  # otp_rate:/loyalty_otp_daily: keys aren't rolled back with the test transaction
        self.property = Property.objects.create(name='Dormer Test', code='loyalty-test')
        self.room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        self.bed = Bed.objects.create(room=self.room, label='A')
        self.staff = get_user_model().objects.create_user(username='loyal-recep', password='pass12345')
        self.staff.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.staff.staff_profile.property = self.property
        self.staff.staff_profile.save()
        grant_redeem_permission(self.staff)

        self.guest = Guest.objects.create(
            name='Repeat Guest', mobile_number='9000000001', address='Addr',
            nationality='Indian', gender=Guest.Gender.MALE, id_type='Passport', id_number='P1',
        )
        # A prior *completed* stay — eligibility for the tier below is
        # earned from this, not from the in-progress stay being checked
        # out (see loyalty.services.guest_stats: an unfinished stay never
        # counts toward a completed-stays threshold).
        GuestStay.objects.create(
            guest=self.guest, property=self.property, bed=self.bed,
            check_in_date=timezone.localdate() - timedelta(days=10),
            checkout_date=timezone.localdate() - timedelta(days=9),
            guest_count=1, purpose_of_visit='Leisure', room_price=Decimal('500'),
            status=GuestStay.Status.CHECKED_OUT,
        )
        self.stay = GuestStay.objects.create(
            guest=self.guest, property=self.property, bed=self.bed,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=1),
            guest_count=1, purpose_of_visit='Leisure', room_price=Decimal('1000'),
            status=GuestStay.Status.APPROVED,
        )
        self.tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=Decimal('10'))

    def _send_and_capture_code(self):
        with patch.object(otp_module, 'deliver_otp') as mock_deliver:
            redemption = services.start_redemption(self.guest, self.stay, self.staff)
        sent_mobile, sent_code = mock_deliver.call_args[0][0], mock_deliver.call_args[0][1]
        self.assertEqual(sent_mobile, self.guest.mobile_number)
        return redemption, sent_code

    def test_send_otp_creates_pending_redemption_without_leaking_the_code(self):
        redemption, code = self._send_and_capture_code()
        self.assertEqual(redemption.status, CouponRedemption.Status.PENDING)
        self.assertEqual(redemption.tier, self.tier)
        self.assertEqual(redemption.discount_percent_applied, self.tier.discount_percent)
        # Only a hash is stored — never the plaintext code.
        self.assertNotEqual(redemption.otp_code, code)
        self.assertEqual(redemption.otp_code, otp_module.hash_otp(code))

    def test_correct_otp_applies_discount_exactly_once(self):
        redemption, code = self._send_and_capture_code()

        success, error = otp_module.verify(redemption, code, redeemed_by=self.staff)
        self.assertTrue(success)
        self.assertIsNone(error)
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, CouponRedemption.Status.VERIFIED)
        self.assertTrue(redemption.otp_verified)
        self.assertEqual(redemption.otp_code, '')  # burned after use
        self.assertEqual(redemption.redeemed_by, self.staff)
        self.assertIsNotNone(redemption.redeemed_at)

        from guests.billing import build_folio
        folio = build_folio(self.stay)
        self.assertIsNotNone(folio['discount_line'])
        self.assertEqual(folio['discount_total'], Decimal('100.00'))  # 10% of 1000
        self.assertEqual(folio['grand_total'], Decimal('900.00'))

        # The exact same code cannot be replayed against the now-verified redemption.
        success_again, error_again = otp_module.verify(redemption, code, redeemed_by=self.staff)
        self.assertFalse(success_again)
        self.assertIn('no longer pending', error_again)

    def test_incorrect_otp_is_rejected_and_applies_nothing(self):
        redemption, _code = self._send_and_capture_code()

        success, error = otp_module.verify(redemption, '000000', redeemed_by=self.staff)
        self.assertFalse(success)
        self.assertIn('Incorrect OTP', error)
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, CouponRedemption.Status.PENDING)
        self.assertEqual(redemption.otp_attempts, 1)

        from guests.billing import build_folio
        folio = build_folio(self.stay)
        self.assertIsNone(folio['discount_line'])

    def test_max_attempts_locks_out_the_redemption(self):
        redemption, _code = self._send_and_capture_code()
        with self.settings(OTP_VERIFY_MAX_ATTEMPTS=2):
            otp_module.verify(redemption, '000000', redeemed_by=self.staff)
            success, error = otp_module.verify(redemption, '000000', redeemed_by=self.staff)
        self.assertFalse(success)
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, CouponRedemption.Status.FAILED)

    def test_expired_otp_is_rejected(self):
        redemption, code = self._send_and_capture_code()
        redemption.otp_created_at = timezone.now() - timedelta(seconds=999999)
        redemption.save(update_fields=['otp_created_at'])

        success, error = otp_module.verify(redemption, code, redeemed_by=self.staff)
        self.assertFalse(success)
        self.assertIn('expired', error.lower())
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, CouponRedemption.Status.EXPIRED)

    def test_a_redeemed_coupon_cannot_be_reused_for_the_same_stay(self):
        redemption, code = self._send_and_capture_code()
        otp_module.verify(redemption, code, redeemed_by=self.staff)

        with self.assertRaises(services.RedemptionError) as ctx:
            services.start_redemption(self.guest, self.stay, self.staff)
        self.assertIn('already redeemed', str(ctx.exception))

    def test_resend_within_cooldown_is_blocked(self):
        self._send_and_capture_code()
        with self.assertRaises(services.RedemptionError) as ctx:
            services.start_redemption(self.guest, self.stay, self.staff)
        self.assertIn('wait', str(ctx.exception))

    def test_daily_send_cap_is_enforced(self):
        with self.settings(LOYALTY_OTP_DAILY_LIMIT=1):
            self._send_and_capture_code()
            # Bypass the 60s resend cooldown to isolate the daily-cap check.
            CouponRedemption.objects.filter(stay=self.stay).update(
                otp_created_at=timezone.now() - timedelta(seconds=999),
            )
            with self.assertRaises(services.RedemptionError) as ctx:
                services.start_redemption(self.guest, self.stay, self.staff)
        self.assertIn('Daily OTP limit', str(ctx.exception))

    def test_otp_verify_form_requires_exactly_six_digits(self):
        self.assertFalse(OtpVerifyForm({'otp': '12345'}).is_valid())
        self.assertFalse(OtpVerifyForm({'otp': 'abcdef'}).is_valid())
        self.assertTrue(OtpVerifyForm({'otp': '123456'}).is_valid())


class LoyaltyViewFlowTests(TestCase):
    """End-to-end through the actual URLs/views, not just the service layer."""

    def setUp(self):
        django_cache.clear()
        self.property = Property.objects.create(name='Dormer Test', code='loyalty-view-test')
        self.room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        self.bed = Bed.objects.create(room=self.room, label='A')
        self.staff = get_user_model().objects.create_user(username='loyal-view-recep', password='pass12345')
        self.staff.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.staff.staff_profile.property = self.property
        self.staff.staff_profile.save()
        grant_redeem_permission(self.staff)

        self.guest = Guest.objects.create(
            name='View Guest', mobile_number='9000000002', address='Addr',
            nationality='Indian', gender=Guest.Gender.MALE, id_type='Passport', id_number='P2',
        )
        GuestStay.objects.create(
            guest=self.guest, property=self.property, bed=self.bed,
            check_in_date=timezone.localdate() - timedelta(days=10),
            checkout_date=timezone.localdate() - timedelta(days=9),
            guest_count=1, purpose_of_visit='Leisure', room_price=Decimal('500'),
            status=GuestStay.Status.CHECKED_OUT,
        )
        self.stay = GuestStay.objects.create(
            guest=self.guest, property=self.property, bed=self.bed,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=1),
            guest_count=1, purpose_of_visit='Leisure', room_price=Decimal('2000'),
            status=GuestStay.Status.APPROVED,
        )
        self.tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=Decimal('10'))
        self.client.login(username='loyal-view-recep', password='pass12345')

    def test_check_eligibility_endpoint(self):
        response = self.client.get(reverse('loyalty:check-eligibility'), {'phone': self.guest.mobile_number})
        data = response.json()
        self.assertTrue(data['eligible'])
        self.assertEqual(data['tier']['name'], 'Silver')

    def test_full_send_then_verify_flow_applies_discount_and_logs_audit(self):
        with patch.object(otp_module, 'deliver_otp') as mock_deliver:
            send_response = self.client.post(reverse('loyalty:send-otp', args=[self.guest.pk]))
        self.assertEqual(send_response.status_code, 200)
        self.assertContains(send_response, 'OTP sent')
        code = mock_deliver.call_args[0][1]

        redemption = CouponRedemption.objects.get(guest=self.guest, stay=self.stay)
        verify_response = self.client.post(
            reverse('loyalty:verify-redeem', args=[redemption.pk]), {'otp': code},
        )
        self.assertContains(verify_response, 'Loyalty discount verified')
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, CouponRedemption.Status.VERIFIED)
        self.assertTrue(AuditLog.objects.filter(action='loyalty.coupon_redeemed').exists())
        # The OTP never appears in the audit trail.
        for entry in AuditLog.objects.filter(action__startswith='loyalty.'):
            self.assertNotIn(code, str(entry.metadata))

    def test_wrong_otp_via_view_shows_error_and_applies_nothing(self):
        with patch.object(otp_module, 'deliver_otp'):
            self.client.post(reverse('loyalty:send-otp', args=[self.guest.pk]))
        redemption = CouponRedemption.objects.get(guest=self.guest, stay=self.stay)

        response = self.client.post(reverse('loyalty:verify-redeem', args=[redemption.pk]), {'otp': '000000'})
        self.assertContains(response, 'Incorrect OTP')
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, CouponRedemption.Status.PENDING)

    def test_guest_register_shows_loyalty_badge_for_eligible_guest(self):
        response = self.client.get(reverse('reception:guest_register'), {'q': self.guest.mobile_number})
        self.assertContains(response, 'Loyalty discount available')


class LoyaltyPermissionTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='loyalty-perm-test')
        self.guest = Guest.objects.create(
            name='Perm Guest', mobile_number='9000000003', address='Addr',
            nationality='Indian', gender=Guest.Gender.MALE, id_type='Passport', id_number='P3',
        )

    def _make_staff(self, username, role, grant=False):
        user = get_user_model().objects.create_user(username=username, password='pass12345')
        user.staff_profile.role = role
        user.staff_profile.property = self.property
        user.staff_profile.save()
        if grant:
            grant_redeem_permission(user)
        return user

    def test_receptionist_without_permission_is_denied(self):
        self._make_staff('recep-no-perm', StaffProfile.Role.RECEPTIONIST, grant=False)
        self.client.login(username='recep-no-perm', password='pass12345')
        response = self.client.get(reverse('loyalty:redeem', args=[self.guest.pk]))
        self.assertEqual(response.status_code, 403)

    def test_receptionist_with_permission_is_allowed(self):
        self._make_staff('recep-with-perm', StaffProfile.Role.RECEPTIONIST, grant=True)
        self.client.login(username='recep-with-perm', password='pass12345')
        response = self.client.get(reverse('loyalty:redeem', args=[self.guest.pk]))
        self.assertEqual(response.status_code, 200)

    def test_non_reception_role_is_denied_even_with_permission(self):
        # Role gate and Django-permission gate are independent — both must pass.
        self._make_staff('inventory-staff', StaffProfile.Role.STAFF, grant=True)
        self.client.login(username='inventory-staff', password='pass12345')
        response = self.client.get(reverse('loyalty:redeem', args=[self.guest.pk]))
        self.assertEqual(response.status_code, 403)

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(reverse('loyalty:redeem', args=[self.guest.pk]))
        self.assertEqual(response.status_code, 302)


class LoyaltyBookingSourceTests(TestCase):
    """Eligible Guest / Booking Sources — a disabled source blocks a
    discount even for an otherwise-qualifying guest."""

    def setUp(self):
        django_cache.clear()
        self.property = Property.objects.create(name='Dormer Test', code='loyalty-source-test')
        self.guest = Guest.objects.create(
            name='Source Guest', mobile_number='9000000010', address='Addr',
            nationality='Indian', gender=Guest.Gender.MALE, id_type='Passport', id_number='PS10',
        )
        GuestStay.objects.create(
            guest=self.guest, property=self.property,
            check_in_date=timezone.localdate() - timedelta(days=5),
            checkout_date=timezone.localdate() - timedelta(days=4),
            guest_count=1, purpose_of_visit='Leisure', status=GuestStay.Status.CHECKED_OUT,
        )
        self.stay = GuestStay.objects.create(
            guest=self.guest, property=self.property,
            check_in_date=timezone.localdate(), checkout_date=timezone.localdate() + timedelta(days=1),
            guest_count=1, purpose_of_visit='Leisure', room_price=Decimal('1000'),
            status=GuestStay.Status.APPROVED, booking_source=GuestCheckinSession.BookingSource.AGODA,
        )
        LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=Decimal('10'))

    def test_disabled_source_is_ineligible_even_though_guest_qualifies(self):
        LoyaltyBookingSourceRule.objects.update_or_create(
            booking_source=GuestCheckinSession.BookingSource.AGODA, defaults={'enabled': False},
        )
        eligible, tier, reason = services.is_eligible_for_discount(self.guest, self.stay)
        self.assertFalse(eligible)
        self.assertIsNone(tier)
        self.assertIn('disabled', reason)

    def test_enabled_source_is_eligible(self):
        LoyaltyBookingSourceRule.objects.update_or_create(
            booking_source=GuestCheckinSession.BookingSource.AGODA, defaults={'enabled': True},
        )
        eligible, tier, _reason = services.is_eligible_for_discount(self.guest, self.stay)
        self.assertTrue(eligible)
        self.assertIsNotNone(tier)

    def test_unconfigured_source_defaults_to_eligible(self):
        # The seed migration provisions every known source, but the
        # function itself must default an unlisted source to eligible.
        LoyaltyBookingSourceRule.objects.filter(booking_source=GuestCheckinSession.BookingSource.AGODA).delete()
        self.assertTrue(services.is_booking_source_eligible(GuestCheckinSession.BookingSource.AGODA))

    def test_start_redemption_blocked_for_disabled_source(self):
        LoyaltyBookingSourceRule.objects.update_or_create(
            booking_source=GuestCheckinSession.BookingSource.AGODA, defaults={'enabled': False},
        )
        staff = get_user_model().objects.create_user(username='source-staff', password='pass12345')
        with self.assertRaises(services.RedemptionError) as ctx:
            services.start_redemption(self.guest, self.stay, staff)
        self.assertIn('disabled', str(ctx.exception))


class LoyaltyAdminUITests(TestCase):
    """Super Admin configuration UI — Settings → Loyalty & Discounts."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='loyalty-adminui-test')
        self.admin = get_user_model().objects.create_user(username='super-admin-loyalty', password='pass12345')
        self.admin.staff_profile.role = StaffProfile.Role.SUPER_ADMIN
        self.admin.staff_profile.save()
        self.receptionist = get_user_model().objects.create_user(username='recep-no-admin', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.save()
        grant_redeem_permission(self.receptionist)

    def test_receptionist_cannot_reach_admin_pages(self):
        self.client.login(username='recep-no-admin', password='pass12345')
        for url_name in ['loyalty:admin-dashboard', 'loyalty:admin-tiers', 'loyalty:admin-sources', 'loyalty:admin-redemptions']:
            response = self.client.get(reverse(url_name))
            self.assertEqual(response.status_code, 403, url_name)

    def test_admin_can_create_a_tier_without_touching_django_admin(self):
        self.client.login(username='super-admin-loyalty', password='pass12345')
        response = self.client.post(reverse('loyalty:admin-tier-add'), {
            'name': 'Gold', 'description': 'Frequent guests', 'condition': LoyaltyDiscountTier.Condition.EITHER,
            'min_stays': 5, 'min_spend': 10000, 'discount_percent': '15', 'priority': 0, 'active': 'on',
        })
        self.assertRedirects(response, reverse('loyalty:admin-tiers'))
        tier = LoyaltyDiscountTier.objects.get(name='Gold')
        self.assertEqual(tier.discount_percent, Decimal('15.00'))
        self.assertTrue(AuditLog.objects.filter(action='loyalty.tier_created').exists())

    def test_tier_form_rejects_a_tier_with_no_threshold(self):
        self.client.login(username='super-admin-loyalty', password='pass12345')
        response = self.client.post(reverse('loyalty:admin-tier-add'), {
            'name': 'Broken', 'condition': LoyaltyDiscountTier.Condition.EITHER,
            'discount_percent': '15', 'priority': 0,
        })
        self.assertEqual(response.status_code, 200)  # re-rendered with errors, not redirected
        self.assertFalse(LoyaltyDiscountTier.objects.filter(name='Broken').exists())

    def test_admin_can_toggle_tier_active(self):
        tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=Decimal('5'))
        self.client.login(username='super-admin-loyalty', password='pass12345')
        self.client.post(reverse('loyalty:admin-tier-toggle', args=[tier.pk]))
        tier.refresh_from_db()
        self.assertFalse(tier.active)

    def test_tier_with_redemption_history_cannot_be_deleted(self):
        tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=Decimal('5'))
        guest = Guest.objects.create(name='G', mobile_number='9', address='A', nationality='I', id_type='P', id_number='X')
        stay = GuestStay.objects.create(
            guest=guest, property=self.property, check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=1), guest_count=1, purpose_of_visit='x',
        )
        CouponRedemption.objects.create(guest=guest, stay=stay, tier=tier, discount_percent_applied=5, status=CouponRedemption.Status.VERIFIED)
        self.client.login(username='super-admin-loyalty', password='pass12345')
        response = self.client.post(reverse('loyalty:admin-tier-delete', args=[tier.pk]))
        self.assertRedirects(response, reverse('loyalty:admin-tiers'))
        self.assertTrue(LoyaltyDiscountTier.objects.filter(pk=tier.pk).exists())

    def test_admin_can_toggle_a_booking_source(self):
        rule = LoyaltyBookingSourceRule.objects.get(booking_source=GuestCheckinSession.BookingSource.AGODA)
        self.assertTrue(rule.enabled)
        self.client.login(username='super-admin-loyalty', password='pass12345')
        self.client.post(reverse('loyalty:admin-source-toggle', args=[rule.pk]))
        rule.refresh_from_db()
        self.assertFalse(rule.enabled)

    def test_sources_page_backfills_missing_choices(self):
        LoyaltyBookingSourceRule.objects.all().delete()
        self.client.login(username='super-admin-loyalty', password='pass12345')
        self.client.get(reverse('loyalty:admin-sources'))
        self.assertEqual(
            LoyaltyBookingSourceRule.objects.count(),
            len(GuestCheckinSession.BookingSource.choices),
        )

    def test_dashboard_shows_verified_redemption_stats(self):
        tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=Decimal('10'))
        guest = Guest.objects.create(name='G2', mobile_number='92', address='A', nationality='I', id_type='P', id_number='X2')
        stay = GuestStay.objects.create(
            guest=guest, property=self.property, check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=1), guest_count=1, purpose_of_visit='x',
        )
        CouponRedemption.objects.create(
            guest=guest, stay=stay, tier=tier, discount_percent_applied=10, discount_amount=Decimal('100'),
            status=CouponRedemption.Status.VERIFIED, redeemed_at=timezone.now(),
        )
        self.client.login(username='super-admin-loyalty', password='pass12345')
        response = self.client.get(reverse('loyalty:admin-dashboard'))
        self.assertEqual(response.context['redeemed_today_count'], 1)
        self.assertEqual(response.context['total_discount_value'], Decimal('100'))
        self.assertEqual(response.context['most_used_tier'], 'Silver')

    def test_void_redemption_frees_the_stay_and_stops_discounting_the_bill(self):
        tier = LoyaltyDiscountTier.objects.create(name='Silver', min_stays=1, discount_percent=Decimal('10'))
        guest = Guest.objects.create(name='G3', mobile_number='93', address='A', nationality='I', id_type='P', id_number='X3')
        stay = GuestStay.objects.create(
            guest=guest, property=self.property, check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=1), guest_count=1, purpose_of_visit='x',
            room_price=Decimal('1000'),
        )
        redemption = CouponRedemption.objects.create(
            guest=guest, stay=stay, tier=tier, discount_percent_applied=10,
            status=CouponRedemption.Status.VERIFIED, redeemed_at=timezone.now(),
        )
        from guests.billing import build_folio
        self.assertIsNotNone(build_folio(stay)['discount_line'])

        self.client.login(username='super-admin-loyalty', password='pass12345')
        self.client.post(reverse('loyalty:admin-redemption-void', args=[redemption.pk]), {'reason': 'Mistaken entry'})
        redemption.refresh_from_db()
        self.assertEqual(redemption.status, CouponRedemption.Status.VOIDED)
        self.assertEqual(redemption.void_reason, 'Mistaken entry')
        self.assertIsNone(build_folio(stay)['discount_line'])

        # Freed for a fresh redemption — no UniqueConstraint violation.
        CouponRedemption.objects.create(guest=guest, stay=stay, tier=tier, discount_percent_applied=10, status=CouponRedemption.Status.VERIFIED)
