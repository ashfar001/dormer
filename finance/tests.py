from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from audit.models import AuditLog
from guests.models import Guest, GuestDocument, GuestLivePhoto, GuestStay
from properties.models import Property

from .models import DailyClosing, Expense, Payment


class PaymentListDetailVoidTests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='payment-flow-test')
        self.accountant = get_user_model().objects.create_user(username='cashier2', password='pass12345')
        self.accountant.staff_profile.property = self.property
        self.accountant.staff_profile.role = StaffProfile.Role.ACCOUNTANT
        self.accountant.staff_profile.save()
        self.admin = get_user_model().objects.create_user(username='propadmin', password='pass12345')
        self.admin.staff_profile.property = self.property
        self.admin.staff_profile.role = StaffProfile.Role.PROPERTY_ADMIN
        self.admin.staff_profile.save()
        self.guest = Guest.objects.create(
            name='Void Guest', mobile_number='7777000011', address='Test',
            nationality='Indian', id_type='Passport', id_number='V123',
        )
        self.payment = Payment.objects.create(
            property=self.property, guest=self.guest, amount=500, method=Payment.Method.CASH,
        )

    def test_payment_list_renders_and_filters(self):
        self.client.login(username='cashier2', password='pass12345')
        response = self.client.get(reverse('finance:payment_list'), {'method': Payment.Method.CASH})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Void Guest')

    def test_payment_detail_renders(self):
        self.client.login(username='cashier2', password='pass12345')
        response = self.client.get(reverse('finance:payment_detail', args=[self.payment.pk]))
        self.assertEqual(response.status_code, 200)

    def test_accountant_can_void_payment(self):
        self.client.login(username='cashier2', password='pass12345')
        response = self.client.post(reverse('finance:payment_void', args=[self.payment.pk]), {'reason': 'Test'})
        self.assertRedirects(response, reverse('finance:payment_detail', args=[self.payment.pk]))
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.VOID)
        self.assertEqual(self.payment.void_reason, 'Test')

    def test_property_admin_can_void_payment_with_reason(self):
        self.client.login(username='propadmin', password='pass12345')
        response = self.client.post(reverse('finance:payment_void', args=[self.payment.pk]), {'reason': 'Duplicate entry'})
        self.assertRedirects(response, reverse('finance:payment_detail', args=[self.payment.pk]))
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.VOID)
        self.assertEqual(self.payment.void_reason, 'Duplicate entry')
        self.assertTrue(AuditLog.objects.filter(action='finance.payment_voided').exists())

    def test_void_without_reason_is_rejected(self):
        self.client.login(username='propadmin', password='pass12345')
        response = self.client.post(reverse('finance:payment_void', args=[self.payment.pk]), {'reason': ''})
        self.assertRedirects(response, reverse('finance:payment_detail', args=[self.payment.pk]))
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.COLLECTED)

    def test_already_void_payment_cannot_be_voided_again(self):
        self.payment.status = Payment.Status.VOID
        self.payment.save()
        self.client.login(username='propadmin', password='pass12345')
        response = self.client.post(reverse('finance:payment_void', args=[self.payment.pk]), {'reason': 'Again'})
        self.assertRedirects(response, reverse('finance:payment_detail', args=[self.payment.pk]))

    def test_expense_list_renders(self):
        Expense.objects.create(property=self.property, category=Expense.Category.SUPPLIES, amount=100, paid_to='Vendor')
        self.client.login(username='cashier2', password='pass12345')
        response = self.client.get(reverse('finance:expense_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Vendor')


class FinancePhase2Tests(TestCase):
    def setUp(self):
        self.property = Property.objects.create(name='Dormer Test', code='dormer-test-finance')
        self.user = get_user_model().objects.create_user(username='cashier', password='pass12345')
        self.user.staff_profile.property = self.property
        self.user.staff_profile.role = StaffProfile.Role.ACCOUNTANT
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

    def test_add_payment_with_stay_selected_validates_and_saves(self):
        stay = GuestStay.objects.create(
            guest=self.guest,
            property=self.property,
            check_in_date=timezone.localdate(),
            checkout_date=timezone.localdate() + timedelta(days=1),
            guest_count=1,
            purpose_of_visit='Tourism',
        )
        self.client.login(username='cashier', password='pass12345')
        response = self.client.post(reverse('finance:add_payment'), {
            'guest': self.guest.pk,
            'stay': stay.pk,
            'amount': '500',
            'method': Payment.Method.CASH,
            'reference': '',
            'notes': '',
        })
        self.assertRedirects(response, reverse('finance:dashboard'))
        payment = Payment.objects.get(stay=stay)
        self.assertEqual(payment.property, self.property)
        self.assertEqual(payment.amount, 500)

    def test_add_payment_rejects_zero_amount(self):
        self.client.login(username='cashier', password='pass12345')
        response = self.client.post(reverse('finance:add_payment'), {
            'guest': self.guest.pk,
            'amount': '0',
            'method': Payment.Method.CASH,
            'reference': '',
            'notes': '',
        })
        self.assertEqual(response.status_code, 200)  # re-renders form with errors
        self.assertFalse(Payment.objects.filter(guest=self.guest, amount=0).exists())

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

    def test_add_closing_computes_totals_from_ledger_not_form_input(self):
        today = timezone.localdate()
        Payment.objects.create(property=self.property, guest=self.guest, amount=600, method=Payment.Method.CASH, paid_at=timezone.now())
        Payment.objects.create(property=self.property, guest=self.guest, amount=200, method=Payment.Method.UPI, paid_at=timezone.now())
        Expense.objects.create(property=self.property, category=Expense.Category.SUPPLIES, amount=50, paid_to='Supplier', spent_at=timezone.now())

        self.client.login(username='cashier', password='pass12345')
        response = self.client.post(reverse('finance:add_closing'), {
            'business_date': today.isoformat(),
            'counted_cash_total': '600',
            'notes': '',
        })
        self.assertRedirects(response, reverse('finance:dashboard'))

        closing = DailyClosing.objects.get(property=self.property, business_date=today)
        self.assertEqual(closing.cash_total, 600)
        self.assertEqual(closing.upi_total, 200)
        self.assertEqual(closing.expense_total, 50)
        self.assertEqual(closing.cash_variance, 0)

    def test_add_closing_flags_cash_variance(self):
        today = timezone.localdate()
        Payment.objects.create(property=self.property, guest=self.guest, amount=600, method=Payment.Method.CASH, paid_at=timezone.now())

        self.client.login(username='cashier', password='pass12345')
        response = self.client.post(reverse('finance:add_closing'), {
            'business_date': today.isoformat(),
            'counted_cash_total': '550',
            'notes': '',
        }, follow=True)

        closing = DailyClosing.objects.get(property=self.property, business_date=today)
        self.assertEqual(closing.cash_variance, -50)
        messages = [str(m) for m in response.context['messages']]
        self.assertTrue(any('variance' in m for m in messages))

    def test_add_closing_twice_for_same_date_updates_instead_of_erroring(self):
        today = timezone.localdate()
        self.client.login(username='cashier', password='pass12345')
        for _ in range(2):
            response = self.client.post(reverse('finance:add_closing'), {
                'business_date': today.isoformat(),
                'counted_cash_total': '0',
                'notes': '',
            })
            self.assertRedirects(response, reverse('finance:dashboard'))
        self.assertEqual(DailyClosing.objects.filter(property=self.property, business_date=today).count(), 1)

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
