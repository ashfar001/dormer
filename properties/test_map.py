import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from bookings.models import Booking
from guests.models import Guest

from .map_layout import build_layout, overlaps
from .models import Bed, Floor, Property, Room


class MapCase(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.property = Property.objects.create(name='Map', code='map')
        self.other = Property.objects.create(name='Other', code='map-other')
        self.d1 = self.make_room('D1', 7)
        self.d2 = self.make_room('D2', 8)
        self.desk = self.user('desk', StaffProfile.Role.RECEPTIONIST)
        self.admin = self.user('boss', StaffProfile.Role.PROPERTY_ADMIN)
        self.client.force_login(self.desk)

    def user(self, name, role, property_obj=None):
        user = get_user_model().objects.create_user(username=name, password='x')
        user.staff_profile.role = role
        user.staff_profile.property = property_obj or self.property
        user.staff_profile.save()
        return user

    def make_room(self, name, beds, property_obj=None, **extra):
        room = Room.objects.create(property=property_obj or self.property, name=name, **extra)
        Bed.objects.bulk_create(Bed(room=room, label=f'{name}-{i}') for i in range(1, beds + 1))
        return room

    def data(self, **params):
        return self.client.get(reverse('properties:map_data'), params)

    def rooms(self, **params):
        return {room['name']: room for floor in self.data(**params).json()['floors'] for room in floor['rooms']}


class AutomaticLayoutTests(MapCase):
    def test_everything_placed_without_overlap_or_saving(self):
        for i, count in enumerate((0, 1, 5, 11, 40, 75)):
            self.make_room(f'X{i}', count)
        [floor] = build_layout(Room.objects.prefetch_related('beds'))
        boxes = [(r['x'], r['y'], r['w'], r['h']) for r in floor['rooms']]
        self.assertEqual(len(boxes), 8)
        for i, a in enumerate(boxes):
            self.assertLessEqual(a[0] + a[2], 24)
            self.assertFalse(any(overlaps(a, b) for b in boxes[i + 1:]))
        for row in floor['rooms']:
            beds = [(b['x'], b['y'], 2, 4) for b in row['beds']]
            for i, a in enumerate(beds):
                self.assertTrue(a[0] + 2 <= row['columns'] and a[1] + 4 <= row['rows'])
                self.assertFalse(any(overlaps(a, b) for b in beds[i + 1:]))
        self.assertFalse(Room.objects.exclude(map_x=None).exists())

    def test_labels_in_natural_order(self):
        room = self.make_room('N', 11)
        [floor] = build_layout(Room.objects.filter(pk=room.pk).prefetch_related('beds'))
        self.assertEqual([b['bed'].label for b in floor['rooms'][0]['beds']][1:3], ['N-2', 'N-3'])


class MapDataTests(MapCase):
    def test_booked_bed_shown_only_for_overlapping_dates(self):
        bed = self.d1.beds.first()
        guest = Guest.objects.create(name='Asha', mobile_number='1', address='x', nationality='India')
        booking = Booking.objects.create(property=self.property, guest=guest, check_in_date=self.today + timedelta(days=2),
                                         checkout_date=self.today + timedelta(days=4))
        booking.beds.add(bed)
        params = {'start': self.today + timedelta(days=3), 'end': self.today + timedelta(days=5)}
        found = next(b for b in self.rooms(**params)['D1']['beds'] if b['id'] == bed.pk)
        self.assertEqual((found['state'], found['guest'], found['selectable']), ('booked', 'Asha', False))
        self.assertEqual(self.rooms(**params)['D1']['free'], 6)
        self.assertEqual(self.rooms()['D1']['free'], 7)
        self.assertEqual(self.rooms(booking=booking.pk, **params)['D1']['free'], 7)

    def test_gender_closes_rooms(self):
        self.make_room('F', 2, dorm_gender='female')
        self.assertEqual(self.rooms(gender='male')['F']['free'], 0)
        self.assertEqual(self.rooms(gender='female')['F']['free'], 2)

    def test_cleaning_beds_only_for_bookings(self):
        self.d1.beds.update(status='cleaning')
        self.assertEqual(self.rooms()['D1']['free'], 7)
        self.assertEqual(self.rooms(purpose='checkin')['D1']['free'], 0)

    def test_bad_input(self):
        for params in ({'start': 'x'}, {'start': '2027-01-02', 'end': '2027-01-01'}, {'purpose': 'x'},
                       {'start': '2027-01-01', 'end': '2029-01-01'}):
            self.assertEqual(self.data(**params).status_code, 400, params)
        self.assertEqual(self.data(booking='x').status_code, 404)

    def test_other_property_is_invisible(self):
        self.make_room('SECRET', 1, self.other)
        booking = Booking.objects.create(property=self.other, check_in_date=self.today, checkout_date=self.today + timedelta(days=1))
        self.assertNotIn('SECRET', self.rooms())
        self.assertEqual(self.data(booking=booking.pk).status_code, 404)

    def test_roles(self):
        self.client.force_login(self.user('cleaner', StaffProfile.Role.STAFF))
        self.assertEqual(self.data().status_code, 403)
        self.client.logout()
        self.assertEqual(self.data().status_code, 302)

    def test_query_count_does_not_grow_with_rooms(self):
        self.data()
        with CaptureQueriesContext(connection, ) as few:
            self.data()
        for i in range(6):
            self.make_room(f'Z{i}', 6)
        with CaptureQueriesContext(connection) as many:
            self.data()
        self.assertEqual(len(few), len(many))

    def test_page_and_calendar_render(self):
        response = self.client.get(reverse('properties:room_map'))
        self.assertContains(response, 'id="roomMap"')
        self.assertNotContains(response, 'Arrange rooms')
        guest = Guest.objects.create(name='Calendar Guest', mobile_number='2', address='x', nationality='India')
        booking = Booking.objects.create(property=self.property, guest=guest, guest_count=2,
                                         check_in_date=self.today, checkout_date=self.today + timedelta(days=2))
        booking.beds.set(self.d1.beds.all()[:2])
        calendar = self.client.get(reverse('properties:stay_calendar'))
        self.assertContains(calendar, f'data-key="b{booking.pk}"', count=2)


class LayoutEditorTests(MapCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        self.layout = self.client.get(reverse('properties:edit_map')).context['rooms']

    def save(self):
        return self.client.post(reverse('properties:save_map'), json.dumps({'rooms': self.layout}), content_type='application/json')

    def refused(self, text):
        response = self.save()
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(text, response.json()['error'])
        self.assertFalse(Room.objects.exclude(map_x=None).exists())

    def test_round_trip_keeps_bed_status(self):
        floor = Floor.objects.create(property=self.property, name='Ground')
        self.d1.beds.update(status='cleaning')
        first, second = self.layout[0]['beds'][:2]
        first['tier'], second['tier'] = 'lower', 'upper'
        second.update(x=first['x'], y=first['y'])
        self.layout[0].update(floor=floor.pk, x=3, y=2, door='left')
        self.assertEqual(self.save().status_code, 200)
        self.d1.refresh_from_db()
        self.assertEqual((self.d1.map_x, self.d1.map_y, self.d1.door_side, self.d1.floor), (3, 2, 'left', floor))
        self.assertEqual(self.d1.beds.filter(status='cleaning').count(), 7)
        self.client.force_login(self.desk)
        beds = {b['id']: b for b in self.rooms()['D1']['beds']}
        self.assertEqual(beds[second['id']]['tier'], 'upper')
        self.client.force_login(self.admin)
        self.client.post(reverse('properties:reset_map'))
        self.assertFalse(Room.objects.exclude(map_x=None).exists())
        self.client.force_login(self.desk)
        beds = {b['id']: b for b in self.rooms()['D1']['beds']}
        self.assertEqual((beds[first['id']]['tier'], beds[second['id']]['tier']), ('lower', 'upper'))
        self.assertEqual((beds[first['id']]['x'], beds[first['id']]['y']), (beds[second['id']]['x'], beds[second['id']]['y']))

    def test_overlaps_and_bounds_refused(self):
        self.layout[1].update(x=self.layout[0]['x'], y=self.layout[0]['y'])
        self.refused('overlaps')

    def test_bed_overlap_refused(self):
        self.layout[0]['beds'][1].update(x=self.layout[0]['beds'][0]['x'] + 1, y=self.layout[0]['beds'][0]['y'])
        self.refused('overlaps')

    def test_floating_upper_bunk_refused(self):
        self.layout[0]['beds'][0]['tier'] = 'upper'
        self.refused('no lower bunk')

    def test_room_off_the_grid_refused(self):
        self.layout[0]['x'] = 23
        self.refused('out of bounds')

    def test_foreign_or_missing_items_refused(self):
        self.layout[0]['id'] = self.make_room('S', 0, self.other).pk
        self.refused('not found')

    def test_missing_bed_refused(self):
        self.layout[0]['beds'].pop()
        self.refused('missing')

    def test_garbage_refused(self):
        for body in ('x', '[]', '{}', '{"rooms": 3}', '{"rooms": [3]}', '{"rooms": [{"id": [], "beds": []}]}'):
            response = self.client.post(reverse('properties:save_map'), body, content_type='application/json')
            self.assertEqual(response.status_code, 400, body)

    def test_new_bed_after_saving_gets_a_free_spot(self):
        self.save()
        bed = Bed.objects.create(room=self.d2, label='D2-9')
        room = {r['name']: r for r in self.client.get(reverse('properties:edit_map')).context['rooms']}['D2']
        spot = next(b for b in room['beds'] if b['id'] == bed.pk)
        self.assertFalse(any(overlaps((spot['x'], spot['y'], 2, 4), (b['x'], b['y'], 2, 4)) for b in room['beds'] if b is not spot))

    def test_receptionist_forbidden(self):
        self.client.force_login(self.desk)
        for name, method in (('edit_map', 'get'), ('save_map', 'post'), ('reset_map', 'post'), ('add_floor', 'post')):
            self.assertEqual(getattr(self.client, method)(reverse(f'properties:{name}')).status_code, 403, name)

    def test_add_floor(self):
        url = reverse('properties:add_floor')
        self.assertTrue(self.client.post(url, {'name': 'First'}).json()['ok'])
        self.assertEqual(self.client.post(url, {'name': 'First'}).status_code, 400)


class FloorsAndDoubleDeckersTests(MapCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)

    def save_room(self, room=None, **fields):
        url = reverse('properties:edit_room', args=[room.pk]) if room else reverse('properties:add_room')
        data = {'name': room.name if room else 'NEW', 'dorm_gender': 'mixed', 'is_active': 'on',
                'bed_count': room.beds.count() if room else 6, **fields}
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, getattr(response, 'context', None) and response.context['form'].errors)
        return Room.objects.get(name=data['name'])

    def beds(self, room):
        self.client.force_login(self.desk)
        beds = {b['label']: b for b in self.rooms()[room.name]['beds']}
        self.client.force_login(self.admin)
        return beds

    def test_floors_stack_by_name(self):
        for name in ('Second floor', 'Roof terrace', 'Ground floor', '1st floor', 'Basement', 'Floor 10'):
            self.make_room(name, 1, floor=Floor.objects.create(property=self.property, name=name))
        self.client.force_login(self.desk)
        self.assertEqual([f['name'] for f in self.data().json()['floors']], [
            'Basement', 'Ground floor', '1st floor', 'Second floor', 'Floor 10', 'Roof terrace', 'No floor set'])

    def test_room_form_adds_floor_and_double_deckers(self):
        room = self.save_room(new_floor='First floor', bed_style='bunk')
        self.assertEqual(room.floor.name, 'First floor')
        beds = self.beds(room)
        self.assertEqual([beds[f'NEW-{i}']['tier'] for i in range(1, 7)], ['lower', 'upper'] * 3)
        self.assertEqual(beds['NEW-3']['x'], beds['NEW-4']['x'])
        self.assertNotEqual(beds['NEW-1']['x'], beds['NEW-3']['x'])
        self.save_room(name='N2', new_floor='first FLOOR')
        self.assertEqual(self.property.floors.count(), 1)

    def test_odd_bed_stays_single_and_pairs_up_when_one_is_added(self):
        room = self.save_room(bed_count=3, bed_style='bunk')
        self.assertEqual([b['tier'] for b in self.beds(room).values()], ['lower', 'upper', 'single'])
        self.save_room(room, bed_count=4, bed_style='bunk')
        self.assertEqual([b['tier'] for b in self.beds(room).values()], ['lower', 'upper'] * 2)

    def test_back_to_single_beds_gives_every_bed_its_own_place(self):
        room = self.save_room(bed_style='bunk')
        self.save_room(room, bed_style='single')
        beds = list(self.beds(room).values())
        self.assertEqual({b['tier'] for b in beds}, {'single'})
        self.assertEqual(len({(b['x'], b['y']) for b in beds}), 6)

    def test_form_without_bed_type_changes_nothing(self):
        room = self.save_room(bed_style='bunk')
        self.save_room(room)
        self.assertEqual(room.beds.filter(tier='upper').count(), 3)

    def test_deleting_one_bunk_leaves_a_single_and_a_saveable_layout(self):
        room = self.save_room(bed_count=4, bed_style='bunk')
        room.beds.get(label='NEW-1').delete()
        beds = self.beds(room)
        self.assertEqual([beds[f'NEW-{i}']['tier'] for i in (2, 3, 4)], ['single', 'lower', 'upper'])
        layout = self.client.get(reverse('properties:edit_map')).context['rooms']
        response = self.client.post(reverse('properties:save_map'), json.dumps({'rooms': layout}), content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)

    def test_changing_floor_does_not_land_on_another_room(self):
        ground = Floor.objects.create(property=self.property, name='Ground')
        Room.objects.filter(pk=self.d1.pk).update(floor=ground, map_x=0, map_y=0, map_w=6, map_h=5)
        Room.objects.filter(pk=self.d2.pk).update(map_x=0, map_y=0, map_w=6, map_h=5)
        self.save_room(self.d2, floor=ground.pk)
        self.client.force_login(self.desk)
        a, b = (self.rooms()[n] for n in ('D1', 'D2'))
        self.assertFalse(overlaps((a['x'], a['y'], a['w'], a['h']), (b['x'], b['y'], b['w'], b['h'])))
