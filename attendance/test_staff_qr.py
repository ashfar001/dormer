from datetime import timedelta
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from requests import ConnectionError as NoConnection

from accounts.models import StaffProfile
from properties.models import Property

from .models import AttendanceRecord, LeaveRequest, PushSubscription, StaffPropertyAssignment
from .notifications import ask_if_here, send_reminder_pushes
from .presence import shift_state
from .staff_qr import new_code
from .test_geofence import ShiftCase

PUSH = 'attendance.notifications.webpush'


class StaffQRCase(ShiftCase):
    def setUp(self):
        super().setUp()
        self.assignment = StaffPropertyAssignment.objects.get_or_create(
            staff=self.staff, property=self.property)[0]
        new_code(self.property)
        self.code = self.property.attendance_qr_token

    def subscribe(self, staff=None):
        staff = staff or self.staff
        return PushSubscription.objects.create(
            staff=staff, endpoint=f'https://push.example.com/{staff.pk}', p256dh='p', auth='a')


class ScanTests(StaffQRCase):
    def test_start_and_end_need_the_code_and_the_place(self):
        self.assertTrue(self.post('clock_in', 0).json()['needs_scan'])
        self.assertTrue(self.post('clock_in', 0, qr='wrong').json()['needs_scan'])
        self.assertEqual(self.post('clock_in', 5000, qr=self.code).status_code, 400)
        self.assertFalse(AttendanceRecord.objects.exists())
        self.assertTrue(self.post('clock_in', 0, qr=self.code).json()['ok'])
        self.assertTrue(self.post('clock_out', 0).json()['needs_scan'])
        self.assertTrue(self.post('clock_out', 0, qr=self.code).json()['ok'])
        self.assertIsNotNone(AttendanceRecord.objects.get().clock_out_at)

    def test_work_can_still_be_ended_after_leaving_without_a_scan(self):
        self.shift(hours=2, inside_minutes=60)
        self.assertTrue(self.post('clock_out', 5000).json()['needs_left_at'])
        left = self.local(timezone.now() - timedelta(minutes=1))
        self.assertTrue(self.post('clock_out', 5000, left_at=left).json()['needs_review'])

    def test_code_is_optional_when_switched_off_and_new_code_ends_the_old(self):
        old = self.code
        new_code(self.property)
        self.assertTrue(self.post('clock_in', 0, qr=old).json()['needs_scan'])
        Property.objects.update(attendance_qr_required=False)
        self.assertTrue(self.post('clock_in', 0).json()['ok'])

    def test_required_without_a_code_never_matches_an_empty_one(self):
        Property.objects.update(attendance_qr_token='')
        self.assertTrue(self.post('clock_in', 0, qr='').json()['needs_scan'])

    def test_phone_camera_link_offers_the_next_step_and_saves_nothing(self):
        url = reverse('attendance:scan', args=[self.code])
        page = self.client.get(url, follow=True)
        self.assertEqual(page.context['scanned']['action'], 'clock-in')
        self.assertContains(page, f'data-qr="{self.code}"')
        self.assertFalse(AttendanceRecord.objects.exists())
        self.shift()
        self.assertEqual(self.client.get(url, follow=True).context['scanned']['action'], 'clock-out')

    def test_phone_camera_link_refuses_strangers_and_old_codes(self):
        page = self.client.get(reverse('attendance:scan', args=['nothing']), follow=True)
        self.assertContains(page, 'no longer used')
        StaffPropertyAssignment.objects.update(is_active=False)
        page = self.client.get(reverse('attendance:scan', args=[self.code]), follow=True)
        self.assertContains(page, 'not assigned')
        self.client.logout()
        self.assertIn('next=', self.client.get(reverse('attendance:scan', args=[self.code])).url)

    def test_page_never_gives_the_code_away(self):
        page = self.client.get(reverse('attendance:my_attendance'))
        self.assertContains(page, 'Scan to start work')
        self.assertNotContains(page, self.code)


class StaffQRPageTests(StaffQRCase):
    url = '/attendance/staff-qr/'

    def test_who_may_see_and_change_it(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self._user('qrdesk', StaffProfile.Role.RECEPTIONIST))
        self.assertContains(self.client.get(self.url), 'data:image/png;base64')
        self.assertEqual(self.client.post(self.url, {'action': 'new_code'}).status_code, 403)
        self.property.refresh_from_db()
        self.assertEqual(self.property.attendance_qr_token, self.code)

    def test_manager_changes_the_rules(self):
        self.client.force_login(self.manager)
        self.client.post(self.url, {'presence_check_minutes': '60'})
        self.property.refresh_from_db()
        self.assertEqual((self.property.presence_check_minutes, self.property.attendance_qr_required), (60, False))
        self.client.post(self.url, {'presence_check_minutes': '7', 'attendance_qr_required': '1'})
        self.property.refresh_from_db()
        self.assertEqual((self.property.presence_check_minutes, self.property.attendance_qr_required), (60, True))
        self.client.post(self.url, {'action': 'new_code'})
        self.property.refresh_from_db()
        self.assertNotEqual(self.property.attendance_qr_token, self.code)

    def test_scan_cannot_be_required_before_there_is_a_code(self):
        Property.objects.update(attendance_qr_token='', attendance_qr_required=False)
        self.client.force_login(self.manager)
        self.client.post(self.url, {'presence_check_minutes': '60', 'attendance_qr_required': '1'})
        self.property.refresh_from_db()
        self.assertFalse(self.property.attendance_qr_required)


class PresenceTests(StaffQRCase):
    def ago(self, minutes):
        return timezone.now() - timedelta(minutes=minutes)

    def test_states(self):
        cases = [
            ('here', {'inside_minutes': 5}),
            ('unsure', {'inside_minutes': 140}),
            ('waiting', {'inside_minutes': 130, 'last_reminder_at': self.ago(4)}),
            ('missing', {'inside_minutes': 130, 'last_reminder_at': self.ago(12)}),
            ('unclear', {'inside_minutes': 130, 'last_reminder_at': self.ago(12), 'last_ping_at': self.ago(8)}),
            ('here', {'inside_minutes': 3, 'last_reminder_at': self.ago(12)}),
            ('away', {'inside_minutes': 9, 'outside_since': self.ago(1)}),
        ]
        for expected, fields in cases:
            with self.subTest(expected):
                self.assertEqual(shift_state(self.shift(hours=4, **fields)), expected)

    def test_asking_and_answering(self):
        record = self.shift(hours=4, inside_minutes=130)
        self.subscribe()
        with patch(PUSH) as push:
            self.assertEqual(send_reminder_pushes()[0], 1)
            self.assertEqual(send_reminder_pushes()[0], 0)
        self.assertEqual(push.call_count, 1)
        record.refresh_from_db()
        self.assertEqual(shift_state(record), 'waiting')
        self.assertEqual(self.post('ping', 0).json()['state'], 'inside')
        record.refresh_from_db()
        self.assertEqual(shift_state(record), 'here')

    def test_failed_push_does_not_count_as_asked(self):
        record = self.shift(hours=4, inside_minutes=130)
        self.assertFalse(ask_if_here(record))
        self.subscribe()
        with patch(PUSH, side_effect=NoConnection):
            self.assertFalse(ask_if_here(record))
        record.refresh_from_db()
        self.assertIsNone(record.last_reminder_at)

    def test_two_runs_at_once_ask_only_once(self):
        first = self.shift(hours=4, inside_minutes=130)
        second = AttendanceRecord.objects.get(pk=first.pk)
        self.subscribe()
        with patch(PUSH) as push:
            self.assertTrue(ask_if_here(first))
            self.assertFalse(ask_if_here(second))
        self.assertEqual(push.call_count, 1)


class WhoIsHereTests(StaffQRCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.manager)
        self.url = reverse('attendance:who_is_here')
        self.ask = reverse('attendance:ask_now')

    def state(self):
        return next(row['state'] for row in self.client.get(self.url).context['rows'] if row['staff'] == self.staff)

    def test_list(self):
        self.assertEqual(self.state(), 'out')
        today = timezone.localdate()
        LeaveRequest.objects.create(staff=self.staff, start_date=today, end_date=today, status='approved')
        self.assertEqual(self.state(), 'leave')
        self.shift()
        self.assertEqual(self.state(), 'here')
        self.assertContains(self.client.get(self.url), 'Notifications are off')

    def test_ask_now(self):
        record = self.shift(hours=3)
        self.assertContains(self.client.post(self.ask, follow=True), 'could not be asked')
        self.subscribe()
        with patch(PUSH) as push:
            self.assertContains(self.client.post(self.ask, {'record': record.pk}, follow=True), 'Asked 1 person')
            self.assertContains(self.client.post(self.ask, follow=True), 'Already asked')
        self.assertEqual(push.call_count, 1)

    def test_only_managers_and_only_their_property(self):
        other = Property.objects.create(name='Other', code='other-geo')
        record = self.shift(hours=3)
        self.subscribe()
        self.client.force_login(self._user('othermanager', StaffProfile.Role.MANAGER, other))
        self.assertNotIn(self.staff, [row['staff'] for row in self.client.get(self.url).context['rows']])
        with patch(PUSH) as push:
            self.client.post(self.ask, {'record': record.pk})
        push.assert_not_called()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.ask).status_code, 403)
