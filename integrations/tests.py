from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from properties.models import Property, Room

from .models import (
    ChannelIntegration,
    ChannelReservation,
    DynamicRateRule,
    NotificationLog,
    NotificationTemplate,
)


class IntegrationsPhase3Tests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Phase 3', code='phase-3')
        self.user = get_user_model().objects.create_user(username='phase3', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.user.staff_profile.save()

    def test_dynamic_rate_rule_calculates_fixed_and_percentage_adjustments(self):
        fixed = DynamicRateRule.objects.create(
            property=self.property,
            name='Weekend lift',
            room_gender=Room.DormGender.MIXED,
            date_from=timezone.localdate(),
            date_to=timezone.localdate() + timedelta(days=5),
            base_price=Decimal('1000'),
            adjustment_type=DynamicRateRule.AdjustmentType.FIXED,
            adjustment_value=Decimal('250'),
            min_occupancy_percent=50,
            max_occupancy_percent=100,
        )
        self.assertEqual(fixed.calculate_rate(occupancy_percent=70), Decimal('1250'))
        self.assertEqual(fixed.calculate_rate(occupancy_percent=20), Decimal('1000'))

        percentage = DynamicRateRule.objects.create(
            property=self.property,
            name='Demand lift',
            date_from=timezone.localdate(),
            date_to=timezone.localdate() + timedelta(days=5),
            base_price=Decimal('1000'),
            adjustment_type=DynamicRateRule.AdjustmentType.PERCENTAGE,
            adjustment_value=Decimal('10'),
        )
        self.assertEqual(percentage.calculate_rate(occupancy_percent=10), Decimal('1100'))

    def test_channel_reservation_is_unique_per_integration_external_id(self):
        channel = ChannelIntegration.objects.create(
            property=self.property,
            provider=ChannelIntegration.Provider.BOOKING_COM,
            display_name='Booking.com Kochi',
        )
        ChannelReservation.objects.create(
            property=self.property,
            integration=channel,
            external_id='OTA-1',
            guest_name='OTA Guest',
            check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=1),
        )
        self.assertEqual(ChannelReservation.objects.filter(integration=channel, external_id='OTA-1').count(), 1)

    def test_integrations_dashboard_and_forms_render(self):
        self.client.login(username='phase3', password='pass12345')
        for name in ['dashboard', 'add_channel', 'add_rate_rule', 'add_template', 'log_notification']:
            response = self.client.get(reverse(f'integrations:{name}'))
            self.assertEqual(response.status_code, 200)

    def test_creating_channel_and_notification_audits(self):
        self.client.login(username='phase3', password='pass12345')
        response = self.client.post(reverse('integrations:add_channel'), {
            'provider': ChannelIntegration.Provider.WEBSITE,
            'display_name': 'Dormer Website',
            'external_property_id': 'WEB-1',
            'api_key_label': 'stored-outside-db',
            'status': ChannelIntegration.Status.ACTIVE,
            'sync_enabled': 'on',
            'notes': '',
        })
        self.assertRedirects(response, reverse('integrations:dashboard'))
        self.assertTrue(AuditLog.objects.filter(action='integrations.channel_created').exists())

        response = self.client.post(reverse('integrations:log_notification'), {
            'channel': NotificationTemplate.Channel.WHATSAPP,
            'recipient': '+919999999999',
            'message': 'Your check-in is approved.',
            'status': NotificationLog.Status.QUEUED,
        })
        self.assertRedirects(response, reverse('integrations:dashboard'))
        self.assertTrue(AuditLog.objects.filter(action='integrations.notification_logged').exists())
