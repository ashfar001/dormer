from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.shortcuts import redirect, render
from django.utils import timezone

from audit.utils import log_action

from .forms import DailyClosingForm, ExpenseForm, PaymentForm
from .models import DailyClosing, Expense, Payment


def _staff_property(user):
    profile = getattr(user, 'staff_profile', None)
    return getattr(profile, 'property', None)


@login_required
def dashboard(request):
    property_obj = _staff_property(request.user)
    payments = Payment.objects.select_related('guest', 'stay', 'property', 'collected_by')
    expenses = Expense.objects.select_related('property', 'recorded_by')
    closings = DailyClosing.objects.select_related('property', 'closed_by')
    if property_obj and not request.user.is_superuser:
        payments = payments.filter(property=property_obj)
        expenses = expenses.filter(property=property_obj)
        closings = closings.filter(property=property_obj)
    today = timezone.localdate()
    context = {
        'payments': payments[:20],
        'expenses': expenses[:20],
        'closings': closings[:10],
        'today_revenue': payments.filter(paid_at__date=today, status=Payment.Status.COLLECTED).aggregate(total=Sum('amount'))['total'] or 0,
        'today_expenses': expenses.filter(spent_at__date=today).aggregate(total=Sum('amount'))['total'] or 0,
        'pending_payments': payments.filter(status=Payment.Status.VOID).count(),
        'refunds': payments.filter(status=Payment.Status.REFUNDED).aggregate(total=Sum('amount'))['total'] or 0,
    }
    return render(request, 'finance/dashboard.html', context)


@login_required
def add_payment(request):
    property_obj = _staff_property(request.user)
    form = PaymentForm(request.POST or None, property=property_obj)
    if request.method == 'POST' and form.is_valid():
        payment = form.save(commit=False)
        payment.property = property_obj
        payment.collected_by = request.user
        payment.save()
        log_action(request, 'finance.payment_collected', obj=payment, property=property_obj)
        messages.success(request, 'Payment recorded.')
        return redirect('finance:dashboard')
    return render(request, 'finance/payment_form.html', {'form': form})


@login_required
def add_expense(request):
    property_obj = _staff_property(request.user)
    form = ExpenseForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        expense = form.save(commit=False)
        expense.property = property_obj
        expense.recorded_by = request.user
        expense.save()
        log_action(request, 'finance.expense_recorded', obj=expense, property=property_obj)
        messages.success(request, 'Expense recorded.')
        return redirect('finance:dashboard')
    return render(request, 'finance/expense_form.html', {'form': form})


@login_required
def add_closing(request):
    property_obj = _staff_property(request.user)
    form = DailyClosingForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        closing = form.save(commit=False)
        closing.property = property_obj
        closing.closed_by = request.user
        closing.save()
        log_action(request, 'finance.daily_closing', obj=closing, property=property_obj)
        messages.success(request, 'Daily closing saved.')
        return redirect('finance:dashboard')
    return render(request, 'finance/closing_form.html', {'form': form})
