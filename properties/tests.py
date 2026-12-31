import datetime

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile

from .models import Bed, MaintenanceTicket, Property, Room, RoomType

User = get_user_model()


class RoomBedCrudTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='room-bed-crud-test')
        self.admin = User.objects.create_user(username='propadmin3', password='pass12345')
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.save()
        self.receptionist = User.objects.create_user(username='recep3', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.save()
        self.room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        self.bed = Bed.objects.create(room=self.room, label='A')

    def test_receptionist_cannot_add_room(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.get(reverse('properties:add_room'))
        self.assertEqual(response.status_code, 403)

    def test_property_admin_can_add_room(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_room'), {
            'name': 'M2', 'dorm_gender': Room.DormGender.FEMALE, 'is_active': 'on', 'bed_count': 4,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        room = Room.objects.get(property=self.property, name='M2')
        self.assertEqual(room.beds.count(), 4)
        self.assertEqual(set(room.beds.values_list('label', flat=True)), {'M2-1', 'M2-2', 'M2-3', 'M2-4'})

    def test_property_admin_can_add_bed(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_bed', args=[self.room.pk]), {
            'label': 'B', 'status': Bed.Status.AVAILABLE,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.assertTrue(Bed.objects.filter(room=self.room, label='B').exists())

    def test_duplicate_bed_label_is_a_form_error_not_a_500(self):
        # `room` is set on the instance rather than being a form field, so
        # Django skips the (room, label) unique_together check and the
        # duplicate used to reach the database as an IntegrityError.
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_bed', args=[self.room.pk]), {
            'label': self.bed.label, 'status': Bed.Status.AVAILABLE,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'label', [f'{self.room.name} already has a bed labelled “{self.bed.label}”.'])
        self.assertEqual(Bed.objects.filter(room=self.room, label=self.bed.label).count(), 1)

    def test_duplicate_bed_label_differing_only_by_case_is_rejected(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_bed', args=[self.room.pk]), {
            'label': self.bed.label.lower(), 'status': Bed.Status.AVAILABLE,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Bed.objects.filter(room=self.room).count(), 1)

    def test_same_bed_label_is_allowed_in_a_different_room(self):
        other_room = Room.objects.create(property=self.property, name='M9')
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_bed', args=[other_room.pk]), {
            'label': self.bed.label, 'status': Bed.Status.AVAILABLE,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.assertTrue(Bed.objects.filter(room=other_room, label=self.bed.label).exists())

    def test_duplicate_room_name_is_a_form_error_not_a_500(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_room'), {
            'name': self.room.name, 'dorm_gender': Room.DormGender.MIXED, 'is_active': 'on', 'bed_count': 1,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'name', [f'{self.property.name} already has a room named “{self.room.name}”.'])
        self.assertEqual(Room.objects.filter(property=self.property, name=self.room.name).count(), 1)

    def test_editing_a_room_can_keep_its_own_name(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:edit_room', args=[self.room.pk]), {
            'name': self.room.name, 'dorm_gender': Room.DormGender.MALE, 'is_active': 'on', 'bed_count': self.room.beds.count(),
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.room.refresh_from_db()
        self.assertEqual(self.room.dorm_gender, Room.DormGender.MALE)

    def test_editing_a_room_can_grow_bed_count(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:edit_room', args=[self.room.pk]), {
            'name': self.room.name, 'dorm_gender': self.room.dorm_gender, 'is_active': 'on', 'bed_count': 3,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.assertEqual(self.room.beds.count(), 3)

    def test_auto_generated_bed_labels_are_prefixed_per_room(self):
        """Different rooms shouldn't all end up with beds named the same
        thing (e.g. every room starting over at "A1", "A2") — the label is
        derived from the room's own name instead.
        """
        self.client.login(username='propadmin3', password='pass12345')
        self.client.post(reverse('properties:add_room'), {
            'name': 'M2', 'dorm_gender': Room.DormGender.MIXED, 'is_active': 'on', 'bed_count': 2,
        })
        other_room = Room.objects.get(property=self.property, name='M2')
        self.assertEqual(set(other_room.beds.values_list('label', flat=True)), {'M2-1', 'M2-2'})
        self.assertFalse(
            set(self.room.beds.values_list('label', flat=True)) & set(other_room.beds.values_list('label', flat=True))
        )

    def test_editing_a_room_can_shrink_bed_count_when_beds_are_free(self):
        Bed.objects.create(room=self.room, label='B')
        self.assertEqual(self.room.beds.count(), 2)
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:edit_room', args=[self.room.pk]), {
            'name': self.room.name, 'dorm_gender': self.room.dorm_gender, 'is_active': 'on', 'bed_count': 1,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.assertEqual(self.room.beds.count(), 1)

    def test_editing_a_room_cannot_shrink_below_occupied_beds(self):
        self.bed.status = Bed.Status.OCCUPIED
        self.bed.save(update_fields=['status'])
        Bed.objects.create(room=self.room, label='B', status=Bed.Status.OCCUPIED)
        Bed.objects.create(room=self.room, label='C')  # available
        self.assertEqual(self.room.beds.count(), 3)
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:edit_room', args=[self.room.pk]), {
            'name': self.room.name, 'dorm_gender': self.room.dorm_gender, 'is_active': 'on', 'bed_count': 1,
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('bed_count', response.context['form'].errors)
        self.assertEqual(self.room.beds.count(), 3)

    def test_receptionist_can_change_bed_status(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(reverse('properties:set_bed_status', args=[self.bed.pk]), {
            'status': Bed.Status.MAINTENANCE,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.MAINTENANCE)

    def test_change_bed_status_via_fetch_returns_json_not_redirect(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(
            reverse('properties:set_bed_status', args=[self.bed.pk]),
            {'status': Bed.Status.MAINTENANCE},
            HTTP_X_REQUESTED_WITH='fetch',
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'set to Maintenance')
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.MAINTENANCE)

    def test_bulk_status_via_fetch_returns_json_not_redirect(self):
        second_bed = Bed.objects.create(room=self.room, label='B2')
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(
            reverse('properties:bulk_set_bed_status'),
            {'bed_ids': [self.bed.pk, second_bed.pk], 'status': Bed.Status.CLEANING},
            HTTP_X_REQUESTED_WITH='fetch',
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '2 beds set to Cleaning')
        self.bed.refresh_from_db()
        second_bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)
        self.assertEqual(second_bed.status, Bed.Status.CLEANING)

    def test_property_admin_can_edit_bed(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:edit_bed', args=[self.bed.pk]), {
            'label': 'A-renamed', 'status': Bed.Status.AVAILABLE,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.label, 'A-renamed')

    def test_cannot_delete_occupied_bed(self):
        self.bed.status = Bed.Status.OCCUPIED
        self.bed.save(update_fields=['status'])
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:delete_bed', args=[self.bed.pk]), follow=True)
        self.assertContains(response, 'currently occupied')
        self.assertTrue(Bed.objects.filter(pk=self.bed.pk).exists())

    def test_property_admin_can_delete_available_bed(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:delete_bed', args=[self.bed.pk]))
        self.assertRedirects(response, reverse('properties:room_map'))
        self.assertFalse(Bed.objects.filter(pk=self.bed.pk).exists())

    def test_cannot_delete_room_with_occupied_bed(self):
        self.bed.status = Bed.Status.OCCUPIED
        self.bed.save(update_fields=['status'])
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:delete_room', args=[self.room.pk]), follow=True)
        self.assertContains(response, 'occupied or reserved bed')
        self.assertTrue(Room.objects.filter(pk=self.room.pk).exists())

    def test_property_admin_can_delete_empty_room(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:delete_room', args=[self.room.pk]))
        self.assertRedirects(response, reverse('properties:room_map'))
        self.assertFalse(Room.objects.filter(pk=self.room.pk).exists())
        self.assertFalse(Bed.objects.filter(room_id=self.room.pk).exists())

    def test_receptionist_can_bulk_set_bed_status(self):
        second_bed = Bed.objects.create(room=self.room, label='B2')
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(reverse('properties:bulk_set_bed_status'), {
            'bed_ids': [self.bed.pk, second_bed.pk],
            'status': Bed.Status.CLEANING,
        })
        self.assertRedirects(response, reverse('properties:room_map'))
        self.bed.refresh_from_db()
        second_bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.CLEANING)
        self.assertEqual(second_bed.status, Bed.Status.CLEANING)

    def test_bulk_status_requires_at_least_one_bed(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(reverse('properties:bulk_set_bed_status'), {
            'bed_ids': [], 'status': Bed.Status.CLEANING,
        }, follow=True)
        self.assertContains(response, 'Select at least one bed')

    def test_bulk_status_skips_occupied_beds_instead_of_freeing_them(self):
        # A guest is actually staying in an occupied bed — only checkout
        # (services.checkout_stay) should release it, never a bulk relabel
        # that happened to sweep it up via "select all".
        self.bed.status = Bed.Status.OCCUPIED
        self.bed.save(update_fields=['status'])
        second_bed = Bed.objects.create(room=self.room, label='B2')
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(reverse('properties:bulk_set_bed_status'), {
            'bed_ids': [self.bed.pk, second_bed.pk],
            'status': Bed.Status.AVAILABLE,
        }, follow=True)
        self.assertContains(response, 'occupied bed')
        self.assertContains(response, 'check the guest out first')
        self.bed.refresh_from_db()
        second_bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.OCCUPIED)
        self.assertEqual(second_bed.status, Bed.Status.AVAILABLE)

    def test_bulk_status_all_occupied_is_an_error_not_a_silent_noop(self):
        self.bed.status = Bed.Status.OCCUPIED
        self.bed.save(update_fields=['status'])
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(reverse('properties:bulk_set_bed_status'), {
            'bed_ids': [self.bed.pk], 'status': Bed.Status.AVAILABLE,
        }, follow=True)
        self.assertContains(response, 'check the guest out first')
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.OCCUPIED)

    def test_rooms_beds_route_redirects_to_room_map(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.get(reverse('properties:rooms_beds'))
        self.assertRedirects(response, reverse('properties:room_map'))

    def test_rooms_beds_page_renders(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.get(reverse('properties:rooms_beds'), follow=True)
        self.assertContains(response, 'id="roomMap"')

    def test_property_admin_can_edit_property(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:edit_property', args=[self.property.pk]), {
            'name': 'Dormer Test Updated', 'address': '123 Main St', 'phone': '9999999999',
        })
        self.assertRedirects(response, reverse('core:settings'))
        self.property.refresh_from_db()
        self.assertEqual(self.property.phone, '9999999999')


class MaintenanceTicketTests(TestCase):
    """Covers the "Create ticket" button on the Maintenance page, which used
    to be a bare <button> with no click handler and no view behind it."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='maintenance-ticket-test')
        self.receptionist = User.objects.create_user(username='recep-maint', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.save()
        self.staff = User.objects.create_user(username='staff-maint', password='pass12345')
        self.staff.staff_profile.role = StaffProfile.Role.STAFF
        self.staff.staff_profile.property = self.property
        self.staff.staff_profile.save()
        self.room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        self.bed = Bed.objects.create(room=self.room, label='A')

    def test_create_ticket_blocks_the_bed_and_shows_up_on_maintenance_page(self):
        self.client.login(username='recep-maint', password='pass12345')
        response = self.client.post(reverse('properties:create_maintenance_ticket'), {
            'bed': self.bed.pk, 'priority': MaintenanceTicket.Priority.HIGH, 'description': 'AC not cooling',
        })
        self.assertRedirects(response, reverse('core:maintenance'))
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.MAINTENANCE)
        ticket = MaintenanceTicket.objects.get(bed=self.bed)
        self.assertEqual(ticket.status, MaintenanceTicket.Status.OPEN)
        self.assertEqual(ticket.created_by, self.receptionist)

        page = self.client.get(reverse('core:maintenance'))
        self.assertContains(page, 'AC not cooling')
        self.assertContains(page, 'High')

    def test_create_ticket_form_shows_priority_picker_and_reporting_context(self):
        self.client.login(username='recep-maint', password='pass12345')
        response = self.client.get(reverse('properties:create_maintenance_ticket'))
        self.assertContains(response, 'priority-picker')
        self.assertContains(response, 'value="high"')
        self.assertContains(response, 'Reporting As')
        self.assertContains(response, 'recep-maint')
        self.assertContains(response, 'Priority Guide')

    def test_staff_role_can_also_create_a_ticket(self):
        # The Maintenance page (core.views.MAINTENANCE_ROLES) is open to
        # both Receptionist and Staff — the ticket view must match.
        self.client.login(username='staff-maint', password='pass12345')
        response = self.client.post(reverse('properties:create_maintenance_ticket'), {
            'bed': self.bed.pk, 'priority': MaintenanceTicket.Priority.LOW, 'description': 'Squeaky bunk ladder',
        })
        self.assertRedirects(response, reverse('core:maintenance'))
        self.assertTrue(MaintenanceTicket.objects.filter(bed=self.bed, created_by=self.staff).exists())

    def test_bed_already_in_maintenance_is_not_offered_for_a_second_ticket(self):
        self.bed.status = Bed.Status.MAINTENANCE
        self.bed.save(update_fields=['status'])
        self.client.login(username='recep-maint', password='pass12345')
        response = self.client.get(reverse('properties:create_maintenance_ticket'))
        self.assertNotIn(self.bed, response.context['form'].fields['bed'].queryset)

    def test_resolving_a_ticket_frees_the_bed(self):
        ticket = MaintenanceTicket.objects.create(bed=self.bed, description='Broken lock', priority=MaintenanceTicket.Priority.MEDIUM)
        self.bed.status = Bed.Status.MAINTENANCE
        self.bed.save(update_fields=['status'])

        self.client.login(username='recep-maint', password='pass12345')
        response = self.client.post(reverse('properties:resolve_maintenance_ticket', args=[ticket.pk]))
        self.assertRedirects(response, reverse('core:maintenance'))

        ticket.refresh_from_db()
        self.bed.refresh_from_db()
        self.assertEqual(ticket.status, MaintenanceTicket.Status.RESOLVED)
        self.assertIsNotNone(ticket.resolved_at)
        self.assertEqual(self.bed.status, Bed.Status.AVAILABLE)

    def test_a_bed_blocked_without_a_ticket_still_shows_on_maintenance_page(self):
        # Beds can also be blocked directly from Rooms & Beds via
        # set_bed_status — the page must not assume every blocked bed has a
        # ticket behind it.
        self.bed.status = Bed.Status.MAINTENANCE
        self.bed.save(update_fields=['status'])
        self.client.login(username='recep-maint', password='pass12345')
        response = self.client.get(reverse('core:maintenance'))
        self.assertContains(response, self.room.name)
        self.assertContains(response, reverse('properties:set_bed_status', args=[self.bed.pk]))

    def test_maintenance_ticket_is_scoped_to_its_property(self):
        other_property = Property.objects.create(name='Other Hostel', code='other-hostel-maint')
        other_room = Room.objects.create(property=other_property, name='O1')
        other_bed = Bed.objects.create(room=other_room, label='Z', status=Bed.Status.MAINTENANCE)
        other_ticket = MaintenanceTicket.objects.create(bed=other_bed, description='Not mine', priority=MaintenanceTicket.Priority.LOW)

        self.client.login(username='recep-maint', password='pass12345')
        response = self.client.post(reverse('properties:resolve_maintenance_ticket', args=[other_ticket.pk]))
        self.assertEqual(response.status_code, 404)


class StockActionPasswordSettingsTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Stock Test', code='stock-password-test')
        self.admin = User.objects.create_user(username='stockadmin', password='pass12345')
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.save()
        self.client.login(username='stockadmin', password='pass12345')

    def test_first_time_setup_shows_set_password_form_without_current_password_field(self):
        response = self.client.get(reverse('core:settings_system'))
        self.assertNotContains(response, 'Current stock password')
        self.assertContains(response, 'Set password')

    def test_setting_password_for_the_first_time_requires_no_current_password(self):
        response = self.client.post(reverse('core:settings_system'), {
            'new_password': 'CorrectHorse1',
            'confirm_password': 'CorrectHorse1',
        })
        self.assertRedirects(response, reverse('core:settings_system'))
        self.property.refresh_from_db()
        self.assertTrue(self.property.has_stock_action_password)
        self.assertTrue(self.property.check_stock_action_password('CorrectHorse1'))

    def test_once_configured_ui_shows_change_password_form_with_current_password_field(self):
        self.property.set_stock_action_password('OldPassword1')
        self.property.save(update_fields=['stock_action_password'])
        response = self.client.get(reverse('core:settings_system'))
        self.assertContains(response, 'Current stock password')
        self.assertContains(response, 'Change password')

    def test_correct_current_password_allows_change(self):
        self.property.set_stock_action_password('OldPassword1')
        self.property.save(update_fields=['stock_action_password'])
        response = self.client.post(reverse('core:settings_system'), {
            'current_password': 'OldPassword1',
            'new_password': 'NewPassword2',
            'confirm_password': 'NewPassword2',
        })
        self.assertRedirects(response, reverse('core:settings_system'))
        self.property.refresh_from_db()
        self.assertTrue(self.property.check_stock_action_password('NewPassword2'))
        self.assertFalse(self.property.check_stock_action_password('OldPassword1'))

    def test_incorrect_current_password_blocks_change(self):
        self.property.set_stock_action_password('OldPassword1')
        self.property.save(update_fields=['stock_action_password'])
        response = self.client.post(reverse('core:settings_system'), {
            'current_password': 'WrongPassword9',
            'new_password': 'NewPassword2',
            'confirm_password': 'NewPassword2',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'current_password', ['Current stock password is incorrect.'])
        self.property.refresh_from_db()
        self.assertTrue(self.property.check_stock_action_password('OldPassword1'))

    def test_new_password_confirmation_mismatch_is_rejected(self):
        response = self.client.post(reverse('core:settings_system'), {
            'new_password': 'CorrectHorse1',
            'confirm_password': 'DifferentHorse1',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'confirm_password', ["Passwords don't match."])
        self.property.refresh_from_db()
        self.assertFalse(self.property.has_stock_action_password)

    def test_weak_new_password_is_rejected_by_django_validators(self):
        response = self.client.post(reverse('core:settings_system'), {
            'new_password': '1234',
            'confirm_password': '1234',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['form'].is_valid())
        self.property.refresh_from_db()
        self.assertFalse(self.property.has_stock_action_password)

    def test_password_is_never_stored_in_plaintext(self):
        self.client.post(reverse('core:settings_system'), {
            'new_password': 'CorrectHorse1',
            'confirm_password': 'CorrectHorse1',
        })
        self.property.refresh_from_db()
        self.assertNotEqual(self.property.stock_action_password, 'CorrectHorse1')
        self.assertTrue(self.property.stock_action_password.startswith('pbkdf2_') or ':' in self.property.stock_action_password)


class PropertyDjangoAdminTests(TestCase):
    """Django Admin's Property management section (superuser-only)."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(username='django_admin', password='pass12345', email='admin@dormer.test')
        self.client.login(username='django_admin', password='pass12345')
        self.property = Property.objects.create(name='Dormer Admin Test', code='admin-test-hostel')

    def test_property_list_view_shows_computed_counts(self):
        room = Room.objects.create(property=self.property, name='M1', dorm_gender=Room.DormGender.MIXED)
        Bed.objects.create(room=room, label='A')
        staff = User.objects.create_user(username='admintest-staff', password='pass12345')
        staff.staff_profile.property = self.property
        staff.staff_profile.save()

        response = self.client.get(reverse('admin:properties_property_changelist'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Dormer Admin Test')
        properties = list(response.context['cl'].result_list)
        listed = next(p for p in properties if p.pk == self.property.pk)
        self.assertEqual(listed._staff_count, 1)
        self.assertEqual(listed._room_count, 1)
        self.assertEqual(listed._bed_count, 1)

    def test_create_property_from_admin(self):
        response = self.client.post(reverse('admin:properties_property_add'), {
            'name': 'Brand New Hostel',
            'code': 'brand-new-hostel',
            'is_active': 'on',
            'address': '1 New Street',
            'phone': '9998887777',
            'email': 'newhostel@dormer.test',
            'checkin_radius_meters': 50,
            'staffprofile_set-TOTAL_FORMS': 0,
            'staffprofile_set-INITIAL_FORMS': 0,
            'staffprofile_set-MIN_NUM_FORMS': 0,
            'staffprofile_set-MAX_NUM_FORMS': 1000,
            'floors-TOTAL_FORMS': 0,
            'floors-INITIAL_FORMS': 0,
            'floors-MIN_NUM_FORMS': 0,
            'floors-MAX_NUM_FORMS': 1000,
            'rooms-TOTAL_FORMS': 0,
            'rooms-INITIAL_FORMS': 0,
            'rooms-MIN_NUM_FORMS': 0,
            'rooms-MAX_NUM_FORMS': 1000,
            '_save': 'Save',
        })
        self.assertEqual(response.status_code, 302)
        created = Property.objects.get(code='brand-new-hostel')
        self.assertEqual(created.name, 'Brand New Hostel')
        self.assertEqual(created.email, 'newhostel@dormer.test')
        self.assertTrue(created.is_active)

    def test_edit_property_from_admin(self):
        response = self.client.post(reverse('admin:properties_property_change', args=[self.property.pk]), {
            'name': 'Dormer Admin Test Renamed',
            'code': self.property.code,
            'is_active': 'on',
            'address': 'Updated address',
            'phone': '9111111111',
            'email': 'updated@dormer.test',
            'checkin_radius_meters': 60,
            'staffprofile_set-TOTAL_FORMS': 0,
            'staffprofile_set-INITIAL_FORMS': 0,
            'staffprofile_set-MIN_NUM_FORMS': 0,
            'staffprofile_set-MAX_NUM_FORMS': 1000,
            'floors-TOTAL_FORMS': 0,
            'floors-INITIAL_FORMS': 0,
            'floors-MIN_NUM_FORMS': 0,
            'floors-MAX_NUM_FORMS': 1000,
            'rooms-TOTAL_FORMS': 0,
            'rooms-INITIAL_FORMS': 0,
            'rooms-MIN_NUM_FORMS': 0,
            'rooms-MAX_NUM_FORMS': 1000,
            '_save': 'Save',
        })
        self.assertEqual(response.status_code, 302)
        self.property.refresh_from_db()
        self.assertEqual(self.property.name, 'Dormer Admin Test Renamed')
        self.assertEqual(self.property.phone, '9111111111')
        self.assertEqual(self.property.email, 'updated@dormer.test')

    def test_assign_new_staff_to_property_via_staffprofile_admin(self):
        # StaffProfile.user is a OneToOneField auto-created for every user,
        # so assigning a not-yet-assigned staff member to a property means
        # editing their existing profile via the StaffProfile admin (the
        # Property page's inline can only show/edit staff already on that
        # property, since a new inline row would collide with the OneToOne).
        staff = User.objects.create_user(username='new-assignee', password='pass12345')
        response = self.client.post(reverse('admin:accounts_staffprofile_change', args=[staff.staff_profile.pk]), {
            'user': staff.pk,
            'role': StaffProfile.Role.RECEPTIONIST,
            'property': self.property.pk,
            '_save': 'Save',
        })
        self.assertEqual(response.status_code, 302)
        staff.refresh_from_db()
        self.assertEqual(staff.staff_profile.property_id, self.property.pk)
        self.assertEqual(staff.staff_profile.role, StaffProfile.Role.RECEPTIONIST)

    def test_reassign_staff_role_via_property_inline(self):
        # Staff already on this property CAN be edited in place from the
        # Property change page (this is what the inline is for).
        staff = User.objects.create_user(username='already-assigned', password='pass12345')
        staff.staff_profile.property = self.property
        staff.staff_profile.role = StaffProfile.Role.STAFF
        staff.staff_profile.save()

        response = self.client.post(reverse('admin:properties_property_change', args=[self.property.pk]), {
            'name': self.property.name,
            'code': self.property.code,
            'is_active': 'on',
            'address': '', 'phone': '', 'email': '',
            'checkin_radius_meters': 50,
            'staffprofile_set-TOTAL_FORMS': 1,
            'staffprofile_set-INITIAL_FORMS': 1,
            'staffprofile_set-MIN_NUM_FORMS': 0,
            'staffprofile_set-MAX_NUM_FORMS': 1000,
            'staffprofile_set-0-id': staff.staff_profile.pk,
            'staffprofile_set-0-user': staff.pk,
            'staffprofile_set-0-role': StaffProfile.Role.MANAGER,
            'floors-TOTAL_FORMS': 0,
            'floors-INITIAL_FORMS': 0,
            'floors-MIN_NUM_FORMS': 0,
            'floors-MAX_NUM_FORMS': 1000,
            'rooms-TOTAL_FORMS': 0,
            'rooms-INITIAL_FORMS': 0,
            'rooms-MIN_NUM_FORMS': 0,
            'rooms-MAX_NUM_FORMS': 1000,
            '_save': 'Save',
        })
        self.assertEqual(response.status_code, 302)
        staff.refresh_from_db()
        self.assertEqual(staff.staff_profile.role, StaffProfile.Role.MANAGER)
        self.assertEqual(staff.staff_profile.property_id, self.property.pk)

    def test_deactivate_action_stops_new_qr_checkins(self):
        response = self.client.post(reverse('admin:properties_property_changelist'), {
            'action': 'deactivate_properties',
            '_selected_action': [self.property.pk],
        })
        self.assertEqual(response.status_code, 302)
        self.property.refresh_from_db()
        self.assertFalse(self.property.is_active)

        guest_response = self.client.get(reverse('guests:qr_start', args=[self.property.code]))
        self.assertEqual(guest_response.status_code, 404)

    def test_activate_action_reverses_deactivation(self):
        self.property.is_active = False
        self.property.save(update_fields=['is_active'])
        response = self.client.post(reverse('admin:properties_property_changelist'), {
            'action': 'activate_properties',
            '_selected_action': [self.property.pk],
        })
        self.assertEqual(response.status_code, 302)
        self.property.refresh_from_db()
        self.assertTrue(self.property.is_active)

    def test_inactive_property_excluded_from_switcher(self):
        other = Property.objects.create(name='Inactive One', code='inactive-one', is_active=False)
        self.superuser.staff_profile.property = None
        self.superuser.staff_profile.save()
        response = self.client.get(reverse('core:home'))
        self.assertNotIn(other, list(response.context.get('switchable_properties', [])))

    def test_non_superuser_staff_cannot_access_django_admin_property_section(self):
        self.client.logout()
        staff = User.objects.create_user(username='regular-staff', password='pass12345')
        staff.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        staff.staff_profile.property = self.property
        staff.staff_profile.save()
        self.client.login(username='regular-staff', password='pass12345')
        response = self.client.get(reverse('admin:properties_property_changelist'))
        self.assertEqual(response.status_code, 302)  # redirected to admin login, not authorized as staff


class RoomBedCountBadgeTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Badge Test', code='badge-test')
        self.admin = User.objects.create_user(username='badgeadmin', password='pass12345')
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.save()
        self.room = Room.objects.create(property=self.property, name='B1', dorm_gender=Room.DormGender.MIXED)

    def _total(self):
        data = self.client.get(reverse('properties:map_data')).json()
        return data['floors'][0]['rooms'][0]['total']

    def test_bed_count_follows_the_beds(self):
        self.client.login(username='badgeadmin', password='pass12345')
        for label in ('A1', 'A2', 'A3'):
            Bed.objects.create(room=self.room, label=label)
        self.assertEqual(self._total(), 3)
        self.client.post(reverse('properties:add_bed', args=[self.room.pk]), {'label': 'A4', 'status': Bed.Status.AVAILABLE})
        self.assertEqual(self._total(), 4)


class StayCalendarTests(TestCase):
    def setUp(self):
        from guests.models import Guest, GuestStay

        self.Guest = Guest
        self.GuestStay = GuestStay

        self.property = Property.objects.create(name='Dormer Calendar Test', code='calendar-test')
        self.receptionist = User.objects.create_user(username='calrecep', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.save()

        self.room_type_a = RoomType.objects.create(property=self.property, name='Standard 4 Bed Female Dorm')
        self.room_type_b = RoomType.objects.create(property=self.property, name='Standard Mixed Dorm')

        self.room = Room.objects.create(
            property=self.property, name='Ensuite Alma-Bay', room_type=self.room_type_a,
            dorm_gender=Room.DormGender.FEMALE,
        )
        self.other_room = Room.objects.create(
            property=self.property, name='Mixed Room', room_type=self.room_type_b,
            dorm_gender=Room.DormGender.MIXED,
        )
        self.bed1 = Bed.objects.create(room=self.room, label='A1')
        self.bed2 = Bed.objects.create(room=self.room, label='A2')
        Bed.objects.create(room=self.other_room, label='B1')

        self.guest = self.Guest.objects.create(
            name='Jane Doe', mobile_number='9999999999', address='Somewhere',
            nationality='Indian', gender='female', id_type='Aadhaar Card', id_number='1234',
        )

        self.today = timezone.localdate()
        self.client.login(username='calrecep', password='pass12345')

    def _make_stay(self, bed, check_in, checkout, **kwargs):
        return self.GuestStay.objects.create(
            guest=self.guest, property=self.property, bed=bed,
            check_in_date=check_in, checkout_date=checkout,
            purpose_of_visit='Leisure', room_price=800,
            status=self.GuestStay.Status.APPROVED,
            **kwargs,
        )

    def test_stay_fully_inside_visible_range(self):
        self._make_stay(self.bed1, self.today + datetime.timedelta(days=2), self.today + datetime.timedelta(days=5))
        response = self.client.get(reverse('properties:stay_calendar'))
        capsule = self._find_capsule(response, self.bed1.pk)
        self.assertEqual(capsule['col_start'], 3)
        self.assertEqual(capsule['span'], 3)
        self.assertFalse(capsule['partial_left'])
        self.assertFalse(capsule['partial_right'])

    def test_stay_starting_before_visible_range_is_clamped_left(self):
        self._make_stay(self.bed1, self.today - datetime.timedelta(days=5), self.today + datetime.timedelta(days=3))
        response = self.client.get(reverse('properties:stay_calendar'))
        capsule = self._find_capsule(response, self.bed1.pk)
        self.assertEqual(capsule['col_start'], 1)
        self.assertTrue(capsule['partial_left'])
        self.assertFalse(capsule['partial_right'])

    def test_stay_ending_after_visible_range_is_clamped_right(self):
        self._make_stay(self.bed1, self.today + datetime.timedelta(days=10), self.today + datetime.timedelta(days=30))
        response = self.client.get(reverse('properties:stay_calendar'))
        capsule = self._find_capsule(response, self.bed1.pk)
        window_days = response.context['window_days']
        self.assertEqual(capsule['col_start'] + capsule['span'] - 1, window_days)
        self.assertTrue(capsule['partial_right'])

    def test_room_type_filter_narrows_rooms(self):
        response = self.client.get(reverse('properties:stay_calendar'), {'room_type': self.room_type_a.pk})
        room_names = [
            row['room'].name
            for group in response.context['floors']
            for row in group['rooms']
        ]
        self.assertIn(self.room.name, room_names)
        self.assertNotIn(self.other_room.name, room_names)

    def _find_capsule(self, response, bed_pk):
        for group in response.context['floors']:
            for row in group['rooms']:
                for bed_row in row['bed_rows']:
                    if bed_row['bed'].pk == bed_pk:
                        self.assertEqual(len(bed_row['capsules']), 1)
                        return bed_row['capsules'][0]
        self.fail(f'No capsule found for bed {bed_pk}')

    def _row(self, bed, **params):
        response = self.client.get(reverse('properties:stay_calendar'), params)
        return next(row for group in response.context['floors'] for room in group['rooms']
                    for row in room['bed_rows'] if row['bed'].pk == bed.pk)

    def test_overdue_guest_stays_visible_and_holds_the_bed_tonight(self):
        self._make_stay(self.bed1, self.today - datetime.timedelta(days=40), self.today - datetime.timedelta(days=30))
        row = self._row(self.bed1)
        self.assertEqual([bar['item']['kind'] for bar in row['capsules']], ['overdue'])
        self.assertEqual([cell['bookable'] for cell in row['cells'][:2]], [False, True])

    def test_guest_leaving_today_shows_while_tonight_can_be_booked(self):
        self._make_stay(self.bed1, self.today - datetime.timedelta(days=2), self.today)
        row = self._row(self.bed1)
        self.assertEqual(row['capsules'][0]['item']['kind'], 'staying')
        self.assertTrue(row['cells'][0]['bookable'])

    def test_early_checkout_frees_the_rest_of_the_nights(self):
        stay = self._make_stay(self.bed1, self.today - datetime.timedelta(days=2), self.today + datetime.timedelta(days=5))
        stay.status = self.GuestStay.Status.CHECKED_OUT
        stay.checked_out_at = timezone.now()
        stay.save()
        row = self._row(self.bed1)
        self.assertEqual(row['capsules'][0]['span'], 0)
        self.assertTrue(all(cell['bookable'] for cell in row['cells']))

    def test_back_to_back_guests_do_not_clash_but_a_double_booking_does(self):
        day = datetime.timedelta(days=1)
        self._make_stay(self.bed1, self.today + day, self.today + 3 * day)
        self._make_stay(self.bed1, self.today + 3 * day, self.today + 5 * day)
        self.assertFalse(any(bar['overlap'] for bar in self._row(self.bed1)['capsules']))
        self._make_stay(self.bed1, self.today + 4 * day, self.today + 6 * day)
        self.assertEqual([(bar['overlap'], bar['lane']) for bar in self._row(self.bed1)['capsules']],
                         [(False, 0), (True, 0), (True, 1)])

    def test_every_free_night_shown_is_one_the_booking_check_accepts(self):
        from properties.availability import states_for_beds

        day = datetime.timedelta(days=1)
        self._make_stay(self.bed1, self.today - 9 * day, self.today - 4 * day)
        self._make_stay(self.bed2, self.today + 2 * day, self.today + 4 * day)
        Bed.objects.filter(label='B1').update(status=Bed.Status.MAINTENANCE)
        for bed in Bed.objects.all():
            for cell in self._row(bed)['cells']:
                single = states_for_beds([bed], cell['date'], cell['date'] + day)[bed.pk]
                self.assertEqual(cell['state'], single, (bed.label, cell['date']))

    def test_past_nights_cannot_be_booked(self):
        row = self._row(self.bed1, start_date=(self.today - datetime.timedelta(days=3)).isoformat())
        self.assertEqual([cell['bookable'] for cell in row['cells'][:4]], [False, False, False, True])

    def test_strange_addresses_still_open_the_page(self):
        for params in ({'start_date': '9999-12-31'}, {'start_date': '0001-01-01'}, {'room_type': 'x'}, {'days': '900'}):
            self.assertEqual(self.client.get(reverse('properties:stay_calendar'), params).status_code, 200, params)

    def test_booking_without_a_bed_is_listed(self):
        from bookings.models import Booking

        booking = Booking.objects.create(property=self.property, guest=self.guest, check_in_date=self.today,
                                         checkout_date=self.today + datetime.timedelta(days=2))
        response = self.client.get(reverse('properties:stay_calendar'))
        self.assertContains(response, 'Bookings with no bed yet')
        self.assertContains(response, reverse('bookings:assign_beds', args=[booking.pk]))

    def test_queries_do_not_grow_with_guests(self):
        url = reverse('properties:stay_calendar')
        self._make_stay(self.bed1, self.today, self.today + datetime.timedelta(days=1))
        self.client.get(url)  # the first visit also stamps the session
        with CaptureQueriesContext(connection) as few:
            self.client.get(url)
        for i in range(2, 8):
            self._make_stay(self.bed1, self.today + datetime.timedelta(days=i), self.today + datetime.timedelta(days=i + 1))
        with CaptureQueriesContext(connection) as many:
            self.client.get(url)
        self.assertEqual(len(few), len(many))
