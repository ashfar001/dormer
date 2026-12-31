from django.urls import reverse

from accounts.models import StaffProfile
from bookings.models import Booking

from .models import Bed, Room
from .test_calendar_drag import CalendarBase


class BuildingDataTests(CalendarBase):
    def get(self, **params):
        return self.client.get(reverse('properties:building_data'), params)

    def data(self, **params):
        response = self.get(**params)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def jobs(self, data):
        return {group['key']: group['items'] for group in data['jobs']}

    def states(self, data):
        return {bed['label']: bed['state'] for floor in data['floors'] for room in floor['rooms'] for bed in room['beds']}

    def test_guest_leaving_today_is_in_the_bed_now_but_not_tonight(self):
        stay = self.stay(self.beds[0], -2, 0)
        data = self.data()
        self.assertTrue(data['is_now'])
        self.assertEqual(self.states(data)['A1'], 'occupied')
        self.assertEqual((data['nights'][0]['filled'], data['nights'][1]['filled'], data['total']), (1, 0, 4))
        leaving = self.jobs(data)['leaving']
        self.assertEqual(leaving[0]['beds'], [self.beds[0].pk])
        self.assertEqual(leaving[0]['url'], reverse('reception:stay_detail', args=[stay.pk]))
        self.assertTrue(leaving[0]['bad'])  # not paid yet

    def test_overdue_guest_counts_every_bed_they_hold(self):
        self.stay(self.beds[0], -5, -1, extra=[self.beds[1]])
        data = self.data()
        self.assertEqual(data['nights'][0]['filled'], 2)
        self.assertEqual(sorted(self.jobs(data)['overdue'][0]['beds']), sorted([self.beds[0].pk, self.beds[1].pk]))

    def test_coming_night_shows_bookings_and_that_days_jobs(self):
        self.booking(3, 5, self.beds[2])
        now, later = self.data(), self.data(day=self.day(3).isoformat())
        self.assertEqual(self.states(now)['A3'], 'free')
        self.assertEqual(self.states(later)['A3'], 'booked')
        self.assertEqual([night['filled'] for night in now['nights'][2:6]], [0, 1, 1, 0])
        self.assertEqual(self.jobs(now)['arriving'], [])
        arriving = self.jobs(later)['arriving'][0]
        self.assertEqual((arriving['action'], arriving['post']), ('Open', False))  # too early to check in

    def test_arrivals_today_can_be_checked_in_or_given_beds(self):
        ready = self.booking(0, 2, self.beds[0])
        waiting = Booking.objects.create(
            property=self.property, check_in_date=self.day(-1), checkout_date=self.day(1), guest_count=2)
        items = self.jobs(self.data())['arriving']
        self.assertEqual([item['action'] for item in items], ['Choose beds', 'Check in'])
        self.assertEqual(items[0]['url'], reverse('bookings:assign_beds', args=[waiting.pk]))
        self.assertEqual((items[1]['url'], items[1]['post']), (reverse('bookings:start_checkin', args=[ready.pk]), True))

    def test_cleaning_bed_is_a_job_until_marked_ready(self):
        Bed.objects.filter(pk=self.beds[3].pk).update(status=Bed.Status.CLEANING)
        self.assertEqual(self.jobs(self.data())['cleaning'][0]['beds'], [self.beds[3].pk])
        self.client.post(reverse('properties:bulk_set_bed_status'), {'bed_ids': [self.beds[3].pk], 'status': 'available'},
                         headers={'X-Requested-With': 'fetch'})
        self.assertEqual(self.jobs(self.data())['cleaning'], [])

    def test_other_properties_stay_private_and_days_are_limited(self):
        room = Room.objects.create(property=self.other, name='Secret', dorm_gender=Room.DormGender.MIXED)
        Bed.objects.create(room=room, label='X1', status=Bed.Status.CLEANING)
        self.assertNotContains(self.get(), 'Secret')
        for bad in ('nope', self.day(-1).isoformat(), self.day(14).isoformat()):
            self.assertEqual(self.get(day=bad).status_code, 400)

    def test_queries_do_not_grow_with_guests(self):
        self.stay(self.beds[0], -1, 0)
        self.get()  # the first request of a session also stamps the staff member's activity
        before = self.count_queries()
        for n, bed in enumerate(self.beds[1:]):
            self.stay(bed, -1, 0, name=f'Guest {n}', mobile=f'900000010{n}')
        self.assertEqual(self.count_queries(), before)

    def count_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as captured:
            self.get()
        return len(captured)


class DashboardBuildingTests(CalendarBase):
    def test_dashboard_shows_the_building_instead_of_the_plain_board(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('core:home'))
        self.assertContains(response, 'id="building"')
        self.assertContains(response, 'id="bookingFormDialog"')
        self.assertNotContains(response, 'id="roomBoard"')

    def test_all_properties_or_no_rooms_keep_the_plain_board(self):
        boss = self.staff('drag-boss', StaffProfile.Role.SUPER_ADMIN, None)
        self.client.force_login(boss)
        self.assertContains(self.client.get(reverse('core:home')), 'id="roomBoard"')
        self.client.force_login(self.staff('drag-new', StaffProfile.Role.PROPERTY_ADMIN, self.other))
        self.assertNotContains(self.client.get(reverse('core:home')), 'id="building"')
