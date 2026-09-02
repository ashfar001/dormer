from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from properties.models import Property

from .geo import haversine_distance_meters
from .models import AttendanceRecord, StaffPropertyAssignment

User = get_user_model()

LONDON = (Decimal('51.500000'), Decimal('-0.140000'))
NEARBY = (Decimal('51.500200'), Decimal('-0.140000'))  # ~22m north
FAR_AWAY = (Decimal('51.510000'), Decimal('-0.140000'))  # ~1.1km north


class HaversineTests(TestCase):
    def test_identical_points_are_zero_distance(self):
        self.assertEqual(round(haversine_distance_meters(0, 0, 0, 0)), 0)

    def test_one_degree_longitude_at_equator_is_about_111km(self):
        distance = haversine_distance_meters(0, 0, 0, 1)
        self.assertAlmostEqual(distance, 111195, delta=500)

    def test_small_offset_is_within_expected_range(self):
        distance = haversine_distance_meters(*LONDON, *NEARBY)
        self.assertTrue(15 <= distance <= 30, distance)


class StaleOpenSessionTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(
            name='Dormer Test', code='stale-property',
            latitude=LONDON[0], longitude=LONDON[1], checkin_radius_meters=50,
        )
        self.staff_user = User.objects.create_user(username='stalestaff', password='pass12345')
        self.staff_user.staff_profile.property = self.property
        self.staff_user.staff_profile.save()

    def test_recent_open_session_is_not_stale(self):
        record = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=2),
        )
        self.assertFalse(record.is_stale_open())

    def test_long_open_session_is_stale(self):
        record = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=13),
        )
        self.assertTrue(record.is_stale_open())

    def test_closed_session_is_never_stale_regardless_of_duration(self):
        record = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=20),
            clock_out_at=timezone.now() - timezone.timedelta(hours=1),
        )
        self.assertFalse(record.is_stale_open())

    def test_session_flagged_only_past_flag_threshold(self):
        just_under = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=7),
        )
        past = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=9),
        )
        self.assertFalse(just_under.is_flagged_open())
        self.assertTrue(past.is_flagged_open())

    def test_due_for_reminder_first_time_at_interval(self):
        record = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=5),
        )
        self.assertTrue(record.due_for_reminder())

    def test_due_for_reminder_not_yet_again_soon_after_last_one(self):
        record = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=5),
            last_reminder_at=timezone.now() - timezone.timedelta(hours=1),
        )
        self.assertFalse(record.due_for_reminder())

    def test_due_for_reminder_again_after_another_full_interval(self):
        record = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=9),
            last_reminder_at=timezone.now() - timezone.timedelta(hours=4, minutes=5),
        )
        self.assertTrue(record.due_for_reminder())


class PushSubscriptionTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(
            name='Dormer Test', code='push-property',
            latitude=LONDON[0], longitude=LONDON[1], checkin_radius_meters=50,
        )
        self.staff_user = User.objects.create_user(username='pushstaff', password='pass12345')
        self.staff_user.staff_profile.property = self.property
        self.staff_user.staff_profile.save()

    def test_save_subscription_creates_record(self):
        import json

        self.client.login(username='pushstaff', password='pass12345')
        response = self.client.post(
            reverse('attendance:save_push_subscription'),
            data=json.dumps({
                'endpoint': 'https://push.example.com/abc123',
                'keys': {'p256dh': 'p256dh-value', 'auth': 'auth-value'},
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        from .models import PushSubscription
        subscription = PushSubscription.objects.get(staff=self.staff_user.staff_profile)
        self.assertEqual(subscription.endpoint, 'https://push.example.com/abc123')

    def test_save_subscription_rejects_malformed_payload(self):
        self.client.login(username='pushstaff', password='pass12345')
        response = self.client.post(
            reverse('attendance:save_push_subscription'),
            data='not json',
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])


class SendReminderPushesTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(
            name='Dormer Test', code='reminder-property',
            latitude=LONDON[0], longitude=LONDON[1], checkin_radius_meters=50,
        )
        self.staff_user = User.objects.create_user(username='reminderstaff', password='pass12345')
        self.staff_user.staff_profile.property = self.property
        self.staff_user.staff_profile.save()

    def test_reminds_and_flags_without_a_working_webpush_call(self):
        from unittest.mock import patch

        from .models import PushSubscription
        from .notifications import send_reminder_pushes

        PushSubscription.objects.create(
            staff=self.staff_user.staff_profile, endpoint='https://push.example.com/x',
            p256dh='p', auth='a',
        )
        due_record = AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=9),
        )
        with patch('attendance.notifications.webpush') as mock_webpush:
            reminded, flagged = send_reminder_pushes()
        mock_webpush.assert_called_once()
        self.assertEqual(reminded, 1)
        self.assertEqual(flagged, 1)
        due_record.refresh_from_db()
        self.assertIsNotNone(due_record.last_reminder_at)
        self.assertIsNotNone(due_record.flagged_at)

    def test_not_due_session_is_skipped(self):
        from unittest.mock import patch

        from .models import PushSubscription
        from .notifications import send_reminder_pushes

        PushSubscription.objects.create(
            staff=self.staff_user.staff_profile, endpoint='https://push.example.com/y',
            p256dh='p', auth='a',
        )
        AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=1),
        )
        with patch('attendance.notifications.webpush') as mock_webpush:
            reminded, flagged = send_reminder_pushes()
        mock_webpush.assert_not_called()
        self.assertEqual(reminded, 0)
        self.assertEqual(flagged, 0)

    def test_expired_subscription_is_deleted_on_410(self):
        from unittest.mock import patch

        from pywebpush import WebPushException

        from .models import PushSubscription
        from .notifications import send_reminder_pushes

        subscription = PushSubscription.objects.create(
            staff=self.staff_user.staff_profile, endpoint='https://push.example.com/z',
            p256dh='p', auth='a',
        )
        AttendanceRecord.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, date=timezone.localdate(),
            clock_in_at=timezone.now() - timezone.timedelta(hours=9),
        )

        class FakeResponse:
            status_code = 410

        with patch('attendance.notifications.webpush', side_effect=WebPushException('gone', response=FakeResponse())):
            send_reminder_pushes()
        self.assertFalse(PushSubscription.objects.filter(pk=subscription.pk).exists())


class AttendanceAssignmentTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(
            name='Dormer Test', code='attendance-property',
            latitude=LONDON[0], longitude=LONDON[1], checkin_radius_meters=50,
        )
        self.other_property = Property.objects.create(name='Other Property', code='attendance-other')

        self.manager = User.objects.create_user(username='attnmanager', password='pass12345')
        self.manager.staff_profile.role = StaffProfile.Role.MANAGER
        self.manager.staff_profile.property = self.property
        self.manager.staff_profile.save()

        self.receptionist = User.objects.create_user(username='attnrecep', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.save()

    def test_receptionist_cannot_manage_assignments(self):
        self.client.login(username='attnrecep', password='pass12345')
        self.assertEqual(self.client.get(reverse('attendance:assignments')).status_code, 403)
        self.assertEqual(self.client.get(reverse('attendance:add_assignment')).status_code, 403)

    def test_manager_can_create_assignment_scoped_to_own_property(self):
        # setUp already gave the receptionist a StaffProfile.property, which the
        # StaffProfile post_save signal auto-syncs into a StaffPropertyAssignment —
        # delete it first so this test can prove the manager's own explicit create works.
        StaffPropertyAssignment.objects.filter(staff=self.receptionist.staff_profile).delete()
        self.client.login(username='attnmanager', password='pass12345')
        response = self.client.post(reverse('attendance:add_assignment'), {
            'staff': self.receptionist.staff_profile.pk,
            'property': self.property.pk,
            'attendance_mode': StaffPropertyAssignment.AttendanceMode.CLOCK_IN_OUT,
        })
        self.assertRedirects(response, reverse('attendance:assignments'))
        assignment = StaffPropertyAssignment.objects.get(staff=self.receptionist.staff_profile)
        self.assertEqual(assignment.property, self.property)
        self.assertEqual(assignment.assigned_by, self.manager)

    def test_manager_cannot_assign_to_another_property(self):
        self.client.login(username='attnmanager', password='pass12345')
        form = self.client.get(reverse('attendance:add_assignment'))
        self.assertNotContains(form, self.other_property.name)


class ClockInOutTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(
            name='Dormer Test', code='clockinout-property',
            latitude=LONDON[0], longitude=LONDON[1], checkin_radius_meters=50,
        )
        self.staff_user = User.objects.create_user(username='clockstaff', password='pass12345')
        self.staff_user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.staff_user.staff_profile.property = self.property
        self.staff_user.staff_profile.save()

    def _assign(self, mode):
        # StaffProfile.property auto-syncs into a StaffPropertyAssignment on save
        # (see attendance/signals.py), so one may already exist from setUp.
        assignment, _created = StaffPropertyAssignment.objects.update_or_create(
            staff=self.staff_user.staff_profile, property=self.property,
            defaults={'attendance_mode': mode, 'is_active': True},
        )
        return assignment

    def test_clock_in_within_radius_succeeds(self):
        self._assign(StaffPropertyAssignment.AttendanceMode.CLOCK_IN_OUT)
        self.client.login(username='clockstaff', password='pass12345')
        response = self.client.post(
            reverse('attendance:clock_in', args=[self.property.pk]),
            {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        record = AttendanceRecord.objects.get(staff=self.staff_user.staff_profile, property=self.property)
        self.assertIsNotNone(record.clock_in_at)

    def test_clock_in_outside_radius_rejected(self):
        self._assign(StaffPropertyAssignment.AttendanceMode.CLOCK_IN_OUT)
        self.client.login(username='clockstaff', password='pass12345')
        response = self.client.post(
            reverse('attendance:clock_in', args=[self.property.pk]),
            {'latitude': str(FAR_AWAY[0]), 'longitude': str(FAR_AWAY[1])},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])
        self.assertFalse(AttendanceRecord.objects.filter(staff=self.staff_user.staff_profile).exists())

    def test_single_checkin_mode_blocks_clock_out(self):
        self._assign(StaffPropertyAssignment.AttendanceMode.SINGLE_CHECKIN)
        self.client.login(username='clockstaff', password='pass12345')
        self.client.post(
            reverse('attendance:clock_in', args=[self.property.pk]),
            {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])},
        )
        response = self.client.post(
            reverse('attendance:clock_out', args=[self.property.pk]),
            {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])
        record = AttendanceRecord.objects.get(staff=self.staff_user.staff_profile, property=self.property)
        self.assertIsNone(record.clock_out_at)

    def test_clock_in_out_mode_computes_hours_worked(self):
        self._assign(StaffPropertyAssignment.AttendanceMode.CLOCK_IN_OUT)
        self.client.login(username='clockstaff', password='pass12345')
        self.client.post(
            reverse('attendance:clock_in', args=[self.property.pk]),
            {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])},
        )
        response = self.client.post(
            reverse('attendance:clock_out', args=[self.property.pk]),
            {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        record = AttendanceRecord.objects.get(staff=self.staff_user.staff_profile, property=self.property)
        self.assertIsNotNone(record.clock_out_at)
        self.assertIsNotNone(record.hours_worked())

    def test_second_clock_in_same_day_starts_new_session(self):
        self._assign(StaffPropertyAssignment.AttendanceMode.CLOCK_IN_OUT)
        self.client.login(username='clockstaff', password='pass12345')
        coords = {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])}
        # First session: clock in, clock out.
        self.client.post(reverse('attendance:clock_in', args=[self.property.pk]), coords)
        self.client.post(reverse('attendance:clock_out', args=[self.property.pk]), coords)
        # Second session, same day — should succeed and create a new record
        # rather than reusing/blocking on the first one.
        response = self.client.post(reverse('attendance:clock_in', args=[self.property.pk]), coords)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        records = AttendanceRecord.objects.filter(staff=self.staff_user.staff_profile, property=self.property)
        self.assertEqual(records.count(), 2)
        open_records = records.filter(clock_out_at__isnull=True)
        self.assertEqual(open_records.count(), 1)

    def test_clock_in_blocked_while_a_session_is_open(self):
        self._assign(StaffPropertyAssignment.AttendanceMode.CLOCK_IN_OUT)
        self.client.login(username='clockstaff', password='pass12345')
        coords = {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])}
        self.client.post(reverse('attendance:clock_in', args=[self.property.pk]), coords)
        response = self.client.post(reverse('attendance:clock_in', args=[self.property.pk]), coords)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])
        self.assertEqual(
            AttendanceRecord.objects.filter(staff=self.staff_user.staff_profile, property=self.property).count(), 1,
        )

    def test_clock_in_without_assignment_rejected(self):
        # StaffProfile.property is auto-synced into a StaffPropertyAssignment (see
        # attendance/signals.py) — disabling attendance tracking is what leaves
        # someone with no assignment despite having a property on their profile.
        self.staff_user.staff_profile.attendance_enabled = False
        self.staff_user.staff_profile.save()
        self.client.login(username='clockstaff', password='pass12345')
        response = self.client.post(
            reverse('attendance:clock_in', args=[self.property.pk]),
            {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])

    def test_disabling_attendance_deactivates_assignment(self):
        self._assign(StaffPropertyAssignment.AttendanceMode.CLOCK_IN_OUT)
        self.staff_user.staff_profile.attendance_enabled = False
        self.staff_user.staff_profile.save()
        assignment = StaffPropertyAssignment.objects.get(staff=self.staff_user.staff_profile, property=self.property)
        self.assertFalse(assignment.is_active)

    def test_assigning_property_auto_creates_assignment(self):
        other_property = Property.objects.create(name='Auto Sync Property', code='auto-sync-property')
        self.staff_user.staff_profile.property = other_property
        self.staff_user.staff_profile.save()
        assignment = StaffPropertyAssignment.objects.get(staff=self.staff_user.staff_profile, property=other_property)
        self.assertTrue(assignment.is_active)


class TestPushNotificationViewTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(
            name='Dormer Test', code='test-push-property',
            latitude=LONDON[0], longitude=LONDON[1], checkin_radius_meters=50,
        )
        self.manager = User.objects.create_user(username='pushviewmanager', password='pass12345')
        self.manager.staff_profile.role = StaffProfile.Role.MANAGER
        self.manager.staff_profile.property = self.property
        self.manager.staff_profile.save()

        self.staff_user = User.objects.create_user(username='pushviewstaff', password='pass12345')
        self.staff_user.staff_profile.property = self.property
        self.staff_user.staff_profile.save()

    def test_manager_gets_error_when_staff_has_no_subscription(self):
        self.client.login(username='pushviewmanager', password='pass12345')
        response = self.client.post(
            reverse('attendance:test_push_notification', args=[self.staff_user.staff_profile.pk]),
        )
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertFalse(data['ok'])
        self.assertIn('Enable clock-out reminders', data['error'])

    def test_manager_gets_sent_count_when_subscribed(self):
        from unittest.mock import patch

        from .models import PushSubscription

        PushSubscription.objects.create(
            staff=self.staff_user.staff_profile, endpoint='https://push.example.com/testview',
            p256dh='p', auth='a',
        )
        self.client.login(username='pushviewmanager', password='pass12345')
        with patch('attendance.notifications.webpush') as mock_webpush:
            response = self.client.post(
                reverse('attendance:test_push_notification', args=[self.staff_user.staff_profile.pk]),
            )
        mock_webpush.assert_called_once()
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['ok'])
        self.assertEqual(data['sent'], 1)
        self.assertEqual(data['total'], 1)

    def test_receptionist_cannot_send_test_push(self):
        self.staff_user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.staff_user.staff_profile.save()
        self.client.login(username='pushviewstaff', password='pass12345')
        response = self.client.post(
            reverse('attendance:test_push_notification', args=[self.staff_user.staff_profile.pk]),
        )
        self.assertEqual(response.status_code, 403)
