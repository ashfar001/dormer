from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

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
        return StaffPropertyAssignment.objects.create(
            staff=self.staff_user.staff_profile, property=self.property, attendance_mode=mode,
        )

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

    def test_clock_in_without_assignment_rejected(self):
        self.client.login(username='clockstaff', password='pass12345')
        response = self.client.post(
            reverse('attendance:clock_in', args=[self.property.pk]),
            {'latitude': str(NEARBY[0]), 'longitude': str(NEARBY[1])},
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['ok'])
