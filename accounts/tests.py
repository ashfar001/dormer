from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from audit.models import AuditLog
from properties.models import Property

from .models import StaffPreset, StaffProfile

User = get_user_model()


class RoleAccessTests(TestCase):
    """Every staff-facing app root must reject roles it wasn't opened to,
    and must never leak data to staff with no assigned property."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='role-test-property')
        self.other_property = Property.objects.create(name='Other Property', code='role-test-other')

    def _make_staff(self, username, role, property_obj):
        user = User.objects.create_user(username=username, password='pass12345')
        user.staff_profile.role = role
        user.staff_profile.property = property_obj
        user.staff_profile.save()
        return user

    def test_receptionist_can_reach_reception_but_not_finance(self):
        user = self._make_staff('recep', StaffProfile.Role.RECEPTIONIST, self.property)
        self.client.login(username='recep', password='pass12345')
        self.assertEqual(self.client.get(reverse('reception:dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('finance:dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('inventory:dashboard')).status_code, 403)

    def test_accountant_can_reach_finance_but_not_reception(self):
        user = self._make_staff('acct', StaffProfile.Role.ACCOUNTANT, self.property)
        self.client.login(username='acct', password='pass12345')
        self.assertEqual(self.client.get(reverse('finance:dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('reports:dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('reception:dashboard')).status_code, 403)

    def test_staff_can_reach_maintenance_but_not_inventory_or_finance(self):
        user = self._make_staff('genstaff', StaffProfile.Role.STAFF, self.property)
        self.client.login(username='genstaff', password='pass12345')
        self.assertEqual(self.client.get(reverse('core:maintenance')).status_code, 200)
        self.assertEqual(self.client.get(reverse('inventory:dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('finance:dashboard')).status_code, 403)

    def test_property_admin_can_reach_every_staff_area(self):
        user = self._make_staff('admin', StaffProfile.Role.PROPERTY_ADMIN, self.property)
        self.client.login(username='admin', password='pass12345')
        for url_name in ('reception:dashboard', 'finance:dashboard', 'inventory:dashboard', 'reports:dashboard', 'core:staff'):
            self.assertEqual(self.client.get(reverse(url_name)).status_code, 200, url_name)

    def test_property_admin_settings_page_scopes_to_own_property_only(self):
        # Regression: scope_queryset(field='pk') against Property's own
        # primary key used to crash (a model instance isn't a valid pk
        # lookup value the way it is for a ForeignKey).
        user = self._make_staff('admin2', StaffProfile.Role.PROPERTY_ADMIN, self.property)
        self.client.login(username='admin2', password='pass12345')
        response = self.client.get(reverse('core:settings'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.property.name)
        self.assertNotContains(response, self.other_property.name)

    def test_superuser_bypasses_role_checks(self):
        User.objects.create_superuser(username='root', password='pass12345', email='root@example.com')
        self.client.login(username='root', password='pass12345')
        for url_name in ('reception:dashboard', 'finance:dashboard', 'inventory:dashboard'):
            self.assertEqual(self.client.get(reverse(url_name)).status_code, 200, url_name)

    def test_staff_with_no_property_is_redirected_not_shown_all_tenants(self):
        user = self._make_staff('orphan', StaffProfile.Role.RECEPTIONIST, None)
        self.client.login(username='orphan', password='pass12345')
        response = self.client.get(reverse('reception:dashboard'))
        self.assertRedirects(response, reverse('core:no_property'))

    def test_default_signal_profile_has_no_property_and_is_blocked(self):
        # Mirrors what createsuperuser/programmatic user creation leaves behind.
        user = User.objects.create_user(username='freshhire', password='pass12345')
        self.assertIsNone(user.staff_profile.property)
        self.client.login(username='freshhire', password='pass12345')
        response = self.client.get(reverse('reception:dashboard'))
        self.assertRedirects(response, reverse('core:no_property'))


class StaffManagementTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='staff-mgmt-property')
        self.other_property = Property.objects.create(name='Other Property', code='staff-mgmt-other')
        self.admin = User.objects.create_user(username='propadmin2', password='pass12345')
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.save()
        self.receptionist = User.objects.create_user(username='recep2', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.save()

    def test_receptionist_cannot_add_staff(self):
        self.client.login(username='recep2', password='pass12345')
        response = self.client.get(reverse('accounts:add_staff'))
        self.assertEqual(response.status_code, 403)

    def test_property_admin_can_create_staff_scoped_to_own_property(self):
        self.client.login(username='propadmin2', password='pass12345')
        response = self.client.post(reverse('accounts:add_staff'), {
            'username': 'newhire',
            'password': 'a-strong-password-99',
            'role': StaffProfile.Role.RECEPTIONIST,
            'property': self.property.pk,
        })
        self.assertRedirects(response, reverse('core:staff'))
        new_user = User.objects.get(username='newhire')
        self.assertEqual(new_user.staff_profile.property, self.property)
        self.assertEqual(new_user.staff_profile.role, StaffProfile.Role.RECEPTIONIST)

    def test_property_admin_can_create_staff_with_attendance_tracking_off(self):
        self.client.login(username='propadmin2', password='pass12345')
        response = self.client.post(reverse('accounts:add_staff'), {
            'username': 'remoteca',
            'password': 'a-strong-password-99',
            'role': StaffProfile.Role.ACCOUNTANT,
            'property': self.property.pk,
            # attendance_enabled deliberately omitted — an unchecked checkbox
        })
        self.assertRedirects(response, reverse('core:staff'))
        new_user = User.objects.get(username='remoteca')
        self.assertFalse(new_user.staff_profile.attendance_enabled)

    def test_property_admin_can_create_staff_with_attendance_tracking_on(self):
        self.client.login(username='propadmin2', password='pass12345')
        response = self.client.post(reverse('accounts:add_staff'), {
            'username': 'onsitestaff',
            'password': 'a-strong-password-99',
            'role': StaffProfile.Role.STAFF,
            'property': self.property.pk,
            'attendance_enabled': 'on',
        })
        self.assertRedirects(response, reverse('core:staff'))
        new_user = User.objects.get(username='onsitestaff')
        self.assertTrue(new_user.staff_profile.attendance_enabled)

    def test_property_admin_can_toggle_attendance_tracking_when_editing_staff(self):
        self.client.login(username='propadmin2', password='pass12345')
        self.assertTrue(self.receptionist.staff_profile.attendance_enabled)
        response = self.client.post(reverse('accounts:edit_staff', args=[self.receptionist.staff_profile.pk]), {
            'role': StaffProfile.Role.RECEPTIONIST,
            'property': self.property.pk,
            # attendance_enabled omitted — turning it off
        })
        self.assertRedirects(response, reverse('core:staff'))
        self.receptionist.staff_profile.refresh_from_db()
        self.assertFalse(self.receptionist.staff_profile.attendance_enabled)

    def test_property_admin_cannot_assign_staff_to_another_property(self):
        self.client.login(username='propadmin2', password='pass12345')
        form = self.client.get(reverse('accounts:add_staff'))
        # The property field is scoped to their own property only.
        self.assertNotContains(form, self.other_property.name)

    def test_property_admin_can_edit_staff_role(self):
        self.client.login(username='propadmin2', password='pass12345')
        response = self.client.post(reverse('accounts:edit_staff', args=[self.receptionist.staff_profile.pk]), {
            'role': StaffProfile.Role.ACCOUNTANT,
            'property': self.property.pk,
        })
        self.assertRedirects(response, reverse('core:staff'))
        self.receptionist.staff_profile.refresh_from_db()
        self.assertEqual(self.receptionist.staff_profile.role, StaffProfile.Role.ACCOUNTANT)

    def test_deactivate_staff_blocks_login(self):
        self.client.login(username='propadmin2', password='pass12345')
        response = self.client.post(reverse('accounts:deactivate_staff', args=[self.receptionist.staff_profile.pk]))
        self.assertRedirects(response, reverse('core:staff'))
        self.receptionist.refresh_from_db()
        self.assertFalse(self.receptionist.is_active)

    def test_admin_cannot_deactivate_self(self):
        self.client.login(username='propadmin2', password='pass12345')
        response = self.client.post(reverse('accounts:deactivate_staff', args=[self.admin.staff_profile.pk]))
        self.assertRedirects(response, reverse('core:staff'))
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)


class StaffPresetTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='preset-property')
        self.other_property = Property.objects.create(name='Other Property', code='preset-other')
        self.admin = User.objects.create_user(username='presetadmin', password='pass12345')
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.save()
        self.receptionist = User.objects.create_user(username='presetrecep', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property
        self.receptionist.staff_profile.save()
        self.superuser = User.objects.create_superuser(username='presetroot', password='pass12345', email='root@example.com')

    def test_receptionist_cannot_access_preset_views(self):
        self.client.login(username='presetrecep', password='pass12345')
        preset = StaffPreset.objects.create(name='Front Desk', role=StaffProfile.Role.RECEPTIONIST, property=self.property)
        self.assertEqual(self.client.get(reverse('accounts:staff_presets')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounts:add_staff_preset')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounts:edit_staff_preset', args=[preset.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounts:deactivate_staff_preset', args=[preset.pk])).status_code, 403)

    def test_property_admin_can_create_preset_scoped_to_own_property(self):
        self.client.login(username='presetadmin', password='pass12345')
        response = self.client.post(reverse('accounts:add_staff_preset'), {
            'name': 'Front Desk',
            'role': StaffProfile.Role.RECEPTIONIST,
            'property': self.property.pk,
            'description': 'Standard receptionist',
        })
        self.assertRedirects(response, reverse('accounts:staff_presets'))
        preset = StaffPreset.objects.get(name='Front Desk')
        self.assertEqual(preset.property, self.property)
        self.assertEqual(preset.created_by, self.admin)

    def test_property_admin_cannot_scope_preset_to_another_property(self):
        self.client.login(username='presetadmin', password='pass12345')
        form = self.client.get(reverse('accounts:add_staff_preset'))
        self.assertNotContains(form, self.other_property.name)

    def test_property_admin_preset_list_excludes_other_property_but_includes_global(self):
        own_preset = StaffPreset.objects.create(name='Own Property Preset', role=StaffProfile.Role.RECEPTIONIST, property=self.property)
        StaffPreset.objects.create(name='Other Property Preset', role=StaffProfile.Role.RECEPTIONIST, property=self.other_property)
        StaffPreset.objects.create(name='Org Wide Preset', role=StaffProfile.Role.ACCOUNTANT, property=None)
        self.client.login(username='presetadmin', password='pass12345')
        response = self.client.get(reverse('accounts:staff_presets'))
        self.assertContains(response, 'Own Property Preset')
        self.assertContains(response, 'Org Wide Preset')
        self.assertNotContains(response, 'Other Property Preset')

    def test_deactivated_preset_hidden_from_add_staff_dropdown_but_visible_in_list(self):
        preset = StaffPreset.objects.create(name='Retiring Preset', role=StaffProfile.Role.RECEPTIONIST, property=self.property)
        self.client.login(username='presetadmin', password='pass12345')
        response = self.client.post(reverse('accounts:deactivate_staff_preset', args=[preset.pk]))
        self.assertRedirects(response, reverse('accounts:staff_presets'))
        preset.refresh_from_db()
        self.assertFalse(preset.is_active)
        list_response = self.client.get(reverse('accounts:staff_presets'))
        self.assertContains(list_response, 'Retiring Preset')
        add_staff_response = self.client.get(reverse('accounts:add_staff'))
        self.assertNotContains(add_staff_response, 'Retiring Preset')

    def test_applying_preset_records_metadata_on_audit_log(self):
        preset = StaffPreset.objects.create(name='Front Desk', role=StaffProfile.Role.RECEPTIONIST, property=self.property)
        self.client.login(username='presetadmin', password='pass12345')
        response = self.client.post(reverse('accounts:add_staff'), {
            'username': 'presethire',
            'password': 'a-strong-password-99',
            'role': StaffProfile.Role.RECEPTIONIST,
            'property': self.property.pk,
            'preset': str(preset.pk),
        })
        self.assertRedirects(response, reverse('core:staff'))
        entry = AuditLog.objects.filter(action='staff.created').latest('created_at')
        self.assertEqual(entry.metadata.get('preset_id'), str(preset.pk))
