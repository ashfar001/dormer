from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from properties.models import Property

from .models import AuditLog
from .utils import _client_ip, log_action

User = get_user_model()


class LogActionTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.property = Property.objects.create(name='Dormer Test', code='audit-test')
        self.user = User.objects.create_user(username='auditor', password='pass12345')

    def test_log_action_without_request_has_no_actor_or_ip(self):
        log = log_action(action='system.startup', property=self.property)
        self.assertIsNone(log.actor)
        self.assertIsNone(log.ip_address)
        self.assertEqual(log.action, 'system.startup')

    def test_log_action_captures_authenticated_actor(self):
        request = self.factory.get('/')
        request.user = self.user
        log = log_action(request, action='guest.approved', property=self.property)
        self.assertEqual(log.actor, self.user)

    def test_log_action_does_not_capture_anonymous_user_as_actor(self):
        from django.contrib.auth.models import AnonymousUser
        request = self.factory.get('/')
        request.user = AnonymousUser()
        log = log_action(request, action='guest.otp_sent', property=self.property)
        self.assertIsNone(log.actor)

    def test_log_action_truncates_object_label(self):
        long_label = 'x' * 400
        log = log_action(action='test.truncate', obj=long_label, property=self.property)
        self.assertEqual(len(log.object_label), 220)

    def test_log_action_stores_metadata(self):
        log = log_action(action='finance.payment_voided', property=self.property, metadata={'reason': 'duplicate'})
        self.assertEqual(log.metadata, {'reason': 'duplicate'})

    def test_client_ip_prefers_first_forwarded_for_hop_over_remote_addr(self):
        request = self.factory.get('/', HTTP_X_FORWARDED_FOR='203.0.113.5, 10.0.0.1')
        request.META['REMOTE_ADDR'] = '10.0.0.1'
        self.assertEqual(_client_ip(request), '203.0.113.5')

    def test_client_ip_falls_back_to_remote_addr_without_forwarded_header(self):
        request = self.factory.get('/')
        request.META['REMOTE_ADDR'] = '127.0.0.1'
        self.assertEqual(_client_ip(request), '127.0.0.1')

    def test_logs_ordered_newest_first(self):
        first = log_action(action='a', property=self.property)
        second = log_action(action='b', property=self.property)
        logs = list(AuditLog.objects.filter(property=self.property))
        self.assertEqual(logs[0], second)
        self.assertEqual(logs[1], first)
