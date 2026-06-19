from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditLog
from guests.models import Guest, GuestDocument, GuestLivePhoto
from properties.models import Property

from .models import DailyClosing, Expense, Payment


class FinancePhase2Tests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='dormer-test-finance')
        self.user = get_user_model().objects.create_user(username='cashier', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.save()
        self.guest = Guest.objects.create(
            name='Finance Guest',
            mobile_number='8888888888',
            address='Test',
            nationality='Indian',
            id_type='Passport',
            id_number='F123',
        )

    def test_finance_dashboard_totals(self):
        Payment.objects.create(property=self.property, guest=self.guest, amount=1000, method=Payment.Method.CASH)
        Expense.objects.create(property=self.property, category=Expense.Category.SUPPLIES, amount=250, paid_to='Supplier')
        self.client.login(username='cashier', password='pass12345')
        response = self.client.get(reverse('finance:dashboard'))
        self.assertContains(response, '1000')
        self.assertContains(response, '250')

    def test_daily_closing_net_total(self):
        closing = DailyClosing.objects.create(
            property=self.property,
            business_date=timezone.localdate(),
            cash_total=1000,
            upi_total=500,
            card_total=250,
            expense_total=300,
            closed_by=self.user,
        )
        self.assertEqual(closing.net_total, 1450)

    def test_report_dashboard_renders(self):
        self.client.login(username='cashier', password='pass12345')
        response = self.client.get(reverse('reports:dashboard'))
        self.assertEqual(response.status_code, 200)

    def test_retention_command_deletes_old_guest_files_and_audits(self):
        old_time = timezone.now() - timedelta(days=220)
        document = GuestDocument.objects.create(
            guest=self.guest,
            property=self.property,
            file=SimpleUploadedFile('old-id.jpg', b'id', content_type='image/jpeg'),
            original_filename='old-id.jpg',
            content_type='image/jpeg',
            file_size=2,
        )
        photo = GuestLivePhoto.objects.create(
            guest=self.guest,
            property=self.property,
            file=SimpleUploadedFile('old-photo.jpg', b'photo', content_type='image/jpeg'),
            file_size=5,
        )
        GuestDocument.objects.filter(pk=document.pk).update(created_at=old_time)
        GuestDocument.objects.filter(pk=document.pk).update(delete_after=old_time)
        GuestLivePhoto.objects.filter(pk=photo.pk).update(captured_at=old_time, delete_after=old_time)

        from django.core.management import call_command

        call_command('delete_expired_guest_files')

        self.assertFalse(GuestDocument.objects.filter(pk=document.pk).exists())
        self.assertFalse(GuestLivePhoto.objects.filter(pk=photo.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action='retention.document_deleted').exists())
        self.assertTrue(AuditLog.objects.filter(action='retention.live_photo_deleted').exists())
