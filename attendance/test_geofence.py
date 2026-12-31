from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from properties.models import Property

from .models import AttendanceRecord, StaffPropertyAssignment
from .services import close_unconfirmed_shifts, record_ping, review_shift

HERE = (10.0, 76.0)
METERS = 1 / 111_195  # one metre north, in degrees of latitude
Mode = StaffPropertyAssignment.AttendanceMode


def north(meters):
    return HERE[0] + meters * METERS, HERE[1]


class ShiftCase(TestCase):
    def setUp(self):
        cache.clear()
        self.property = Property.objects.create(
            name='Dormer Test', code='geo', latitude=HERE[0], longitude=HERE[1], checkin_radius_meters=50)
        self.user = self._user('geostaff', StaffProfile.Role.STAFF)
        self.manager = self._user('geomanager', StaffProfile.Role.MANAGER)
        self.staff = self.user.staff_profile
        self.client.force_login(self.user)

    def _user(self, name, role, property_obj=None):
        user = get_user_model().objects.create_user(username=name, password='pass12345')
        user.staff_profile.role = role
        user.staff_profile.property = property_obj or self.property
        user.staff_profile.save()
        return user

    def shift(self, hours=1, inside_minutes=0, staff=None, **extra):
        now = timezone.now()
        return AttendanceRecord.objects.create(
            staff=staff or self.staff, property=self.property, date=timezone.localdate(),
            clock_in_at=now - timedelta(hours=hours),
            last_inside_at=now - timedelta(minutes=inside_minutes), **extra)

    def local(self, value):
        return timezone.localtime(value).strftime('%Y-%m-%dT%H:%M')

    def post(self, name, meters=None, accuracy=10, args=None, **data):
        if meters is not None:
            lat, lon = north(meters)
            data.update(latitude=lat, longitude=lon, accuracy=accuracy)
        return self.client.post(reverse(f'attendance:{name}', args=args or [self.property.pk]), data)


class PingTests(ShiftCase):
    def test_inside_reading_confirms_presence(self):
        record = self.shift(inside_minutes=90, outside_since=timezone.now())
        self.assertEqual(self.post('ping', 20).json()['state'], 'inside')
        record.refresh_from_db()
        self.assertLess(timezone.now() - record.last_inside_at, timedelta(seconds=30))
        self.assertIsNone(record.outside_since)

    def test_far_reading_ends_shift_at_last_confirmed_time(self):
        record = self.shift(hours=3, inside_minutes=10)
        expected = record.last_inside_at
        self.assertEqual(self.post('ping', 5000).json()['state'], 'ended')
        record.refresh_from_db()
        self.assertEqual(record.clock_out_at, expected)
        self.assertEqual(record.end_method, AttendanceRecord.EndMethod.AUTO_LEFT)
        self.assertFalse(record.needs_review)
        self.assertTrue(AuditLog.objects.filter(action='attendance.shift_ended').exists())

    def test_far_reading_after_a_long_gap_needs_review(self):
        record = self.shift(hours=8, inside_minutes=400)
        self.post('ping', 5000)
        record.refresh_from_db()
        self.assertTrue(record.needs_review)
        self.assertTrue(record.awaiting_leave_time)

    def test_one_borderline_reading_does_not_end_shift_but_two_apart_do(self):
        record = self.shift()
        self.assertEqual(self.post('ping', 120).json()['state'], 'outside')
        self.assertEqual(self.post('ping', 120).json()['state'], 'outside')
        AttendanceRecord.objects.update(outside_since=timezone.now() - timedelta(minutes=3))
        self.assertEqual(self.post('ping', 120).json()['state'], 'ended')
        record.refresh_from_db()
        self.assertIsNotNone(record.clock_out_at)

    def test_vague_or_marginal_readings_change_nothing(self):
        record = self.shift()
        self.assertEqual(self.post('ping', 5000, accuracy=2000).json()['state'], 'unsure')
        self.assertEqual(self.post('ping', 75, accuracy=5).json()['state'], 'unsure')
        self.assertEqual(self.post('ping', 120, accuracy=60).json()['state'], 'unsure')
        record.refresh_from_db()
        self.assertIsNone(record.clock_out_at)
        self.assertIsNone(record.outside_since)

    def test_bad_input_and_no_shift(self):
        self.assertEqual(self.post('ping', 0).json()['state'], 'no_shift')
        self.shift()
        self.assertEqual(self.post('ping').status_code, 400)
        self.assertEqual(self.post('ping', latitude='nan', longitude='76').status_code, 400)

    def test_ping_after_the_shift_ended_is_harmless(self):
        record = self.shift(clock_out_at=timezone.now())
        self.assertEqual(record_ping(record, *HERE, 5), 'ended')


class EndWorkTests(ShiftCase):
    def test_inside_ends_now_without_review(self):
        record = self.shift()
        self.assertTrue(self.post('clock_out', 10).json()['ok'])
        record.refresh_from_db()
        self.assertEqual(record.end_method, AttendanceRecord.EndMethod.NORMAL)
        self.assertFalse(record.needs_review)

    def test_from_home_asks_for_time_then_needs_review(self):
        record = self.shift(hours=9, inside_minutes=300)
        response = self.post('clock_out', 4000)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json()['needs_left_at'])
        left = timezone.now() - timedelta(hours=2)
        self.assertTrue(self.post('clock_out', 4000, left_at=self.local(left)).json()['ok'])
        record.refresh_from_db()
        self.assertEqual(record.end_method, AttendanceRecord.EndMethod.AWAY)
        self.assertTrue(record.needs_review)
        self.assertEqual(self.local(record.clock_out_at), self.local(left))

    def test_works_without_location(self):
        self.shift()
        self.assertEqual(self.post('clock_out').status_code, 409)
        self.assertTrue(self.post('clock_out', left_at=self.local(timezone.now())).json()['ok'])

    def test_leave_time_must_be_in_range(self):
        record = self.shift(hours=9, inside_minutes=300)
        for left in (timezone.now() - timedelta(hours=6), timezone.now() + timedelta(hours=1)):
            self.assertEqual(self.post('clock_out', left_at=self.local(left)).status_code, 400)
        record.refresh_from_db()
        self.assertIsNone(record.clock_out_at)

    def test_reporting_leave_time_after_automatic_end(self):
        record = self.shift(hours=9, inside_minutes=300)
        self.post('ping', 5000)
        left = timezone.now() - timedelta(hours=2)
        self.post('report_left', args=[record.pk], left_at=self.local(left))
        record.refresh_from_db()
        self.assertEqual(self.local(record.clock_out_at), self.local(left))
        self.assertTrue(record.needs_review)
        self.assertFalse(record.awaiting_leave_time)

    def test_cannot_report_for_someone_else(self):
        record = self.shift(staff=self.manager.staff_profile)
        self.assertEqual(self.post('report_left', args=[record.pk], left_at='2026-01-01T10:00').status_code, 404)


class ForgottenShiftTests(ShiftCase):
    def test_ended_after_ten_hours_without_confirmation(self):
        old = self.shift(hours=14, inside_minutes=11 * 60)
        fresh = self.shift(hours=14, inside_minutes=60, staff=self.manager.staff_profile)
        expected = old.last_inside_at
        self.assertEqual(close_unconfirmed_shifts(), 1)
        old.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(old.clock_out_at, expected)
        self.assertEqual(old.end_method, AttendanceRecord.EndMethod.AUTO_TIMEOUT)
        self.assertTrue(old.needs_review)
        self.assertIsNone(fresh.clock_out_at)

    def test_page_view_ends_it_without_celery(self):
        record = self.shift(hours=14, inside_minutes=11 * 60)
        self.assertContains(self.client.get(reverse('attendance:my_attendance')), 'When did you leave?')
        record.refresh_from_db()
        self.assertIsNotNone(record.clock_out_at)

    def test_record_from_before_location_checks_existed(self):
        record = self.shift(hours=30)
        AttendanceRecord.objects.update(last_inside_at=None)
        close_unconfirmed_shifts()
        record.refresh_from_db()
        self.assertEqual(record.clock_out_at, record.clock_in_at)
        self.assertTrue(record.needs_review)


class SingleDailyCheckinTests(ShiftCase):
    def setUp(self):
        super().setUp()
        StaffPropertyAssignment.objects.filter(staff=self.staff).update(attendance_mode=Mode.SINGLE_CHECKIN)

    def test_consecutive_days_work_and_same_day_repeat_is_refused(self):
        self.assertTrue(self.post('clock_in', 5).json()['ok'])
        self.assertEqual(self.post('clock_in', 5).status_code, 400)
        AttendanceRecord.objects.update(
            date=timezone.localdate() - timedelta(days=1), clock_in_at=timezone.now() - timedelta(days=1),
            last_inside_at=timezone.now() - timedelta(days=1))
        self.assertTrue(self.post('clock_in', 5).json()['ok'])

    def test_never_swept_pinged_or_reminded(self):
        self.shift(hours=20, inside_minutes=1200)
        self.assertEqual(close_unconfirmed_shifts(), 0)
        self.assertEqual(self.post('ping', 5000).json()['state'], 'no_shift')
        from .models import PushSubscription
        from .notifications import send_reminder_pushes
        PushSubscription.objects.create(staff=self.staff, endpoint='https://p.example/1', p256dh='p', auth='a')
        with patch('attendance.notifications.webpush') as push:
            self.assertEqual(send_reminder_pushes(), (0, 0))
        push.assert_not_called()


class ReviewTests(ShiftCase):
    def ended(self, **extra):
        return self.shift(hours=9, inside_minutes=300, clock_out_at=timezone.now() - timedelta(hours=5),
                          end_method=AttendanceRecord.EndMethod.AUTO_LEFT, needs_review=True, **extra)

    def test_manager_corrects_and_confirms(self):
        record = self.ended()
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse('attendance:review')), 'geostaff')
        end = timezone.now() - timedelta(hours=1)
        self.post('confirm_review', args=[record.pk], clock_out_at=self.local(end))
        record.refresh_from_db()
        self.assertFalse(record.needs_review)
        self.assertEqual(record.reviewed_by, self.manager)
        self.assertEqual(self.local(record.clock_out_at), self.local(end))

    def test_manager_cannot_confirm_or_edit_own(self):
        record = self.ended(staff=self.manager.staff_profile)
        self.client.force_login(self.manager)
        self.post('confirm_review', args=[record.pk], clock_out_at=self.local(timezone.now()))
        response = self.client.post(reverse('attendance:edit_record', args=[record.pk]), {
            'clock_in_at': self.local(record.clock_in_at), 'clock_out_at': self.local(timezone.now()),
            'confirm_password': 'pass12345'})
        self.assertRedirects(response, reverse('attendance:records'))
        record.refresh_from_db()
        self.assertTrue(record.needs_review)

    def test_staff_forbidden_and_other_property_hidden(self):
        record = self.ended()
        self.assertEqual(self.client.get(reverse('attendance:review')).status_code, 403)
        other = Property.objects.create(name='Other', code='geo-other')
        self.client.force_login(self._user('othermanager', StaffProfile.Role.MANAGER, other))
        self.assertEqual(self.post('confirm_review', args=[record.pk], clock_out_at='2026-01-01T10:00').status_code, 404)

    def test_invalid_times_refused(self):
        record = self.ended()
        for value in (timezone.now() + timedelta(hours=1), record.clock_in_at - timedelta(hours=1)):
            with self.assertRaises(ValidationError):
                review_shift(record, value, self.manager)

    def test_export_marks_unconfirmed(self):
        self.ended()
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse('attendance:records_export')).status_code, 200)
        self.assertContains(self.client.get(reverse('attendance:records')), 'To confirm')
