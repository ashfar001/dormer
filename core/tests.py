from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from properties.models import Bed, MaintenanceTicket, Property, Room

from .pagination import paginate


class ErrorPageTests(TestCase):
    """Branded 403/404/500 pages must actually be the templates Django's
    default error handlers pick up (bare names, not app-namespaced)."""

    @override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'])
    def test_404_renders_branded_template(self):
        response = self.client.get('/this-route-does-not-exist/')
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Page not found", status_code=404)

    def test_403_from_role_denial_renders_branded_template(self):
        property_obj = Property.objects.create(name='Dormer Test', code='core-403-test')
        user = get_user_model().objects.create_user(username='noaccess', password='pass12345')
        user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        user.staff_profile.property = property_obj
        user.staff_profile.save()
        self.client.login(username='noaccess', password='pass12345')
        response = self.client.get(reverse('finance:dashboard'))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "don't have access", status_code=403)


class PaginationTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='core-pagination-test')
        self.user = get_user_model().objects.create_user(username='auditor', password='pass12345')
        self.user.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.user.staff_profile.property = self.property
        self.user.staff_profile.save()
        for i in range(60):
            AuditLog.objects.create(property=self.property, action=f'test.action.{i}')

    def test_paginate_helper_slices_by_page_param(self):
        factory_request = type('Req', (), {'GET': {'page': '2'}})()
        page = paginate(factory_request, AuditLog.objects.all(), per_page=10)
        self.assertEqual(page.number, 2)
        self.assertEqual(len(page.object_list), 10)

    def test_audit_logs_page_two_renders_different_rows(self):
        self.client.login(username='auditor', password='pass12345')
        page_one = self.client.get(reverse('core:audit_logs'))
        page_two = self.client.get(reverse('core:audit_logs'), {'page': 2})
        self.assertEqual(page_one.status_code, 200)
        self.assertEqual(page_two.status_code, 200)
        self.assertContains(page_one, 'Page 1 of')
        self.assertContains(page_two, 'Page 2 of')


class PropertySwitcherTests(TestCase):
    def setUp(self):
        self.property_a = Property.objects.create(name='Property A', code='switcher-a')
        self.property_b = Property.objects.create(name='Property B', code='switcher-b')
        self.super_admin = get_user_model().objects.create_superuser(
            username='superadmin', password='pass12345', email='super@example.com',
        )
        self.receptionist = get_user_model().objects.create_user(username='fixedstaff', password='pass12345')
        self.receptionist.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.receptionist.staff_profile.property = self.property_a
        self.receptionist.staff_profile.save()

    def test_superuser_can_switch_active_property(self):
        self.client.login(username='superadmin', password='pass12345')
        response = self.client.post(reverse('core:switch_property'), {'property_id': self.property_b.pk})
        self.assertEqual(response.status_code, 302)
        home = self.client.get(reverse('core:home'))
        self.assertEqual(home.context['current_property'], self.property_b)

    def test_superuser_can_clear_to_all_properties(self):
        self.client.login(username='superadmin', password='pass12345')
        self.client.post(reverse('core:switch_property'), {'property_id': self.property_b.pk})
        self.client.post(reverse('core:switch_property'), {'property_id': ''})
        home = self.client.get(reverse('core:home'))
        self.assertIsNone(home.context['current_property'])

    def test_fixed_staff_cannot_switch_property(self):
        self.client.login(username='fixedstaff', password='pass12345')
        self.client.post(reverse('core:switch_property'), {'property_id': self.property_b.pk})
        # Their assigned property is unaffected by the POST since they're not a global admin.
        home = self.client.get(reverse('core:home'))
        self.assertEqual(home.context['current_property'], self.property_a)

    def test_switcher_form_itself_renders_a_csrf_token(self):
        # A missing {% csrf_token %} inside this specific <form> is what
        # actually broke the switcher in the browser — the page as a whole
        # already has a csrfmiddlewaretoken field from the logout form, so
        # asserting against the full page body wouldn't have caught it.
        self.client.login(username='superadmin', password='pass12345')
        page = self.client.get(reverse('core:home'))
        html = page.content.decode()
        form_start = html.index('action="/switch-property/"')
        form_end = html.index('</form>', form_start)
        form_html = html[form_start:form_end]
        self.assertIn('csrfmiddlewaretoken', form_html)

    def test_switcher_form_in_sidebar_actually_submits_under_real_csrf_enforcement(self):
        # The plain test Client disables CSRF checks, which is exactly how
        # a missing {% csrf_token %} in the sidebar form template slipped
        # through before: it 403'd for real users in the browser but never
        # failed a test. Drive this one end-to-end with enforcement on.
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.login(username='superadmin', password='pass12345')
        page = csrf_client.get(reverse('core:home'))
        self.assertContains(page, 'name="csrfmiddlewaretoken"')
        token = page.cookies['csrftoken'].value
        response = csrf_client.post(
            reverse('core:switch_property'),
            {'property_id': self.property_b.pk, 'csrfmiddlewaretoken': token},
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 302)


class DashboardStatusCacheTests(TestCase):
    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.property = Property.objects.create(name='Dormer Test', code='dash-status-cache-test')
        self.user = get_user_model().objects.create_user(username='dashuser', password='pass12345')
        self.user.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.user.staff_profile.property = self.property
        self.user.staff_profile.save()
        self.client.login(username='dashuser', password='pass12345')

    def test_dashboard_status_reuses_cached_payload_within_window(self):
        AuditLog.objects.create(property=self.property, action='before.poll')
        first = self.client.get(reverse('core:dashboard_status')).json()
        # A log created after the first poll should not appear in the second
        # poll's response while the cached payload is still fresh.
        AuditLog.objects.create(property=self.property, action='after.poll')
        second = self.client.get(reverse('core:dashboard_status')).json()
        self.assertEqual(first, second)

    def test_dashboard_status_query_count_is_bounded_on_cache_hit(self):
        self.client.get(reverse('core:dashboard_status'))  # warms the cache
        with self.assertNumQueries(4):
            self.client.get(reverse('core:dashboard_status'))


class StaffLandingPageTests(TestCase):
    """Where each role lands on `core:home` — and whether attendance is
    even asked of them — depends on role and the per-staff toggle."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='landing-page-test')

    def _make_staff(self, username, role, attendance_enabled=True):
        user = get_user_model().objects.create_user(username=username, password='pass12345')
        user.staff_profile.role = role
        user.staff_profile.property = self.property
        user.staff_profile.attendance_enabled = attendance_enabled
        user.staff_profile.save()
        return user

    def test_accountant_home_redirects_to_finance_dashboard(self):
        self._make_staff('ca_landing', StaffProfile.Role.ACCOUNTANT)
        self.client.login(username='ca_landing', password='pass12345')
        response = self.client.get(reverse('core:home'))
        self.assertRedirects(response, reverse('finance:dashboard'))

    def test_accountant_does_not_get_the_mobile_staff_shell(self):
        self._make_staff('ca_shell', StaffProfile.Role.ACCOUNTANT)
        self.client.login(username='ca_shell', password='pass12345')
        response = self.client.get(reverse('finance:dashboard'))
        self.assertFalse(response.context['staff_shell'])

    def test_receptionist_still_lands_on_mobile_staff_dashboard(self):
        self._make_staff('recep_landing', StaffProfile.Role.RECEPTIONIST)
        self.client.login(username='recep_landing', password='pass12345')
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'core/staff_dashboard.html')

    def test_staff_with_attendance_disabled_sees_not_required_not_a_nag(self):
        self._make_staff('nostaff_attend', StaffProfile.Role.STAFF, attendance_enabled=False)
        self.client.login(username='nostaff_attend', password='pass12345')
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.context['hero']['state'], 'disabled')
        self.assertNotContains(response, 'No property assigned for attendance')

    def test_staff_with_deactivated_assignment_still_gets_the_nag(self):
        # StaffProfile.property auto-syncs into a StaffPropertyAssignment (see
        # attendance/signals.py), so "unassigned" now only happens when a
        # manager deactivates the assignment directly (Attendance ->
        # Assignments) without touching the staff's property.
        from attendance.models import StaffPropertyAssignment

        user = self._make_staff('unassigned_attend', StaffProfile.Role.STAFF, attendance_enabled=True)
        StaffPropertyAssignment.objects.filter(staff=user.staff_profile).update(is_active=False)
        self.client.login(username='unassigned_attend', password='pass12345')
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.context['hero']['state'], 'unassigned')
        self.assertContains(response, 'No property assigned for attendance')

    def test_assigning_property_clears_the_unassigned_nag(self):
        self._make_staff('now_assigned', StaffProfile.Role.STAFF, attendance_enabled=True)
        self.client.login(username='now_assigned', password='pass12345')
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.context['hero']['state'], 'out')
        self.assertNotContains(response, 'No property assigned for attendance')


class MaintenancePageTests(TestCase):
    """The Maintenance page's priority filter and recently-resolved panel
    (core.views.maintenance_page)."""

    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='maintenance-page-test')
        room = Room.objects.create(property=self.property, name='Room 1', dorm_gender=Room.DormGender.MIXED)
        self.high_bed = Bed.objects.create(room=room, label='A', status=Bed.Status.MAINTENANCE)
        self.low_bed = Bed.objects.create(room=room, label='B', status=Bed.Status.MAINTENANCE)
        self.unticketed_bed = Bed.objects.create(room=room, label='C', status=Bed.Status.MAINTENANCE)
        self.high_ticket = MaintenanceTicket.objects.create(
            bed=self.high_bed, description='AC not cooling', priority=MaintenanceTicket.Priority.HIGH,
        )
        self.low_ticket = MaintenanceTicket.objects.create(
            bed=self.low_bed, description='Squeaky ladder', priority=MaintenanceTicket.Priority.LOW,
        )
        self.resolved_ticket = MaintenanceTicket.objects.create(
            bed=Bed.objects.create(room=room, label='D'),
            description='Broken lock',
            priority=MaintenanceTicket.Priority.MEDIUM,
            status=MaintenanceTicket.Status.RESOLVED,
            resolved_at=timezone.now(),
        )
        self.staff = get_user_model().objects.create_user(username='maint_staff', password='pass12345')
        self.staff.staff_profile.role = StaffProfile.Role.RECEPTIONIST
        self.staff.staff_profile.property = self.property
        self.staff.staff_profile.save()
        self.client.login(username='maint_staff', password='pass12345')

    def test_unfiltered_page_lists_every_maintenance_bed_high_priority_first(self):
        response = self.client.get(reverse('core:maintenance'))
        self.assertEqual(response.status_code, 200)
        beds = response.context['maintenance_beds']
        self.assertEqual([bed.pk for bed in beds], [self.high_bed.pk, self.low_bed.pk, self.unticketed_bed.pk])
        self.assertEqual(response.context['high_priority_count'], 1)

    def test_priority_filter_only_shows_matching_tickets(self):
        response = self.client.get(reverse('core:maintenance'), {'priority': 'high'})
        beds = response.context['maintenance_beds']
        self.assertEqual([bed.pk for bed in beds], [self.high_bed.pk])
        # A bed blocked without a ticket has no priority to match and drops out of a filtered view.
        self.assertNotIn(self.unticketed_bed.pk, [bed.pk for bed in beds])

    def test_invalid_priority_value_is_ignored_rather_than_erroring(self):
        response = self.client.get(reverse('core:maintenance'), {'priority': 'not-a-real-priority'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['priority_filter'], '')
        self.assertEqual(len(response.context['maintenance_beds']), 3)

    def test_recently_resolved_panel_shows_tickets_closed_this_week(self):
        response = self.client.get(reverse('core:maintenance'))
        resolved = response.context['recently_resolved']
        self.assertEqual([ticket.pk for ticket in resolved], [self.resolved_ticket.pk])
        self.assertEqual(response.context['resolved_week_count'], 1)
        self.assertContains(response, 'Broken lock')

    def test_resolved_tickets_older_than_a_week_are_excluded(self):
        self.resolved_ticket.resolved_at = timezone.now() - timedelta(days=10)
        self.resolved_ticket.save()
        response = self.client.get(reverse('core:maintenance'))
        self.assertEqual(list(response.context['recently_resolved']), [])
        self.assertEqual(response.context['resolved_week_count'], 0)
