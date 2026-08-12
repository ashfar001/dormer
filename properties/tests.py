from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.models import StaffProfile

from .models import Bed, MaintenanceTicket, Property, Room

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
            'name': 'M2', 'dorm_gender': Room.DormGender.FEMALE, 'is_active': 'on',
        })
        self.assertRedirects(response, reverse('properties:rooms_beds'))
        self.assertTrue(Room.objects.filter(property=self.property, name='M2').exists())

    def test_property_admin_can_add_bed(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_bed', args=[self.room.pk]), {
            'label': 'B', 'status': Bed.Status.AVAILABLE,
        })
        self.assertRedirects(response, reverse('properties:rooms_beds'))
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
        self.assertRedirects(response, reverse('properties:rooms_beds'))
        self.assertTrue(Bed.objects.filter(room=other_room, label=self.bed.label).exists())

    def test_duplicate_room_name_is_a_form_error_not_a_500(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:add_room'), {
            'name': self.room.name, 'dorm_gender': Room.DormGender.MIXED, 'is_active': 'on',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context['form'], 'name', [f'{self.property.name} already has a room named “{self.room.name}”.'])
        self.assertEqual(Room.objects.filter(property=self.property, name=self.room.name).count(), 1)

    def test_editing_a_room_can_keep_its_own_name(self):
        self.client.login(username='propadmin3', password='pass12345')
        response = self.client.post(reverse('properties:edit_room', args=[self.room.pk]), {
            'name': self.room.name, 'dorm_gender': Room.DormGender.MALE, 'is_active': 'on',
        })
        self.assertRedirects(response, reverse('properties:rooms_beds'))
        self.room.refresh_from_db()
        self.assertEqual(self.room.dorm_gender, Room.DormGender.MALE)

    def test_receptionist_can_change_bed_status(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.post(reverse('properties:set_bed_status', args=[self.bed.pk]), {
            'status': Bed.Status.MAINTENANCE,
        })
        self.assertRedirects(response, reverse('properties:rooms_beds'))
        self.bed.refresh_from_db()
        self.assertEqual(self.bed.status, Bed.Status.MAINTENANCE)

    def test_rooms_beds_page_renders(self):
        self.client.login(username='recep3', password='pass12345')
        response = self.client.get(reverse('properties:rooms_beds'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'M1')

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
        self.assertContains(response, 'Open room')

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
