import csv
from datetime import timedelta

from django.contrib import messages
from django.db.models import Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from audit.utils import log_action
from core.pagination import paginate
from guests.models import GuestStay

from .forms import DailyClosingForm, ExpenseForm, PaymentForm, VoidPaymentForm
from .models import DailyClosing, Expense, Payment

FINANCE_ROLES = (Role.ACCOUNTANT,)


@role_required(*FINANCE_ROLES)
def dashboard(request):
    payments = scope_queryset(request, Payment.objects.select_related('guest', 'stay', 'property', 'collected_by'))
    expenses = scope_queryset(request, Expense.objects.select_related('property', 'recorded_by'))
    closings = scope_queryset(request, DailyClosing.objects.select_related('property', 'closed_by'))
    today = timezone.localdate()

    today_revenue = payments.filter(paid_at__date=today, status=Payment.Status.COLLECTED).aggregate(total=Sum('amount'))['total'] or 0
    today_expenses = expenses.filter(spent_at__date=today).aggregate(total=Sum('amount'))['total'] or 0
    month_revenue = payments.filter(
        paid_at__year=today.year, paid_at__month=today.month, status=Payment.Status.COLLECTED,
    ).aggregate(total=Sum('amount'))['total'] or 0
    month_expenses = expenses.filter(
        spent_at__year=today.year, spent_at__month=today.month,
    ).aggregate(total=Sum('amount'))['total'] or 0

    pending_stays = scope_queryset(
        request,
        GuestStay.objects.filter(
            status=GuestStay.Status.APPROVED,
            payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL],
        ),
    )
    outstanding_amount = 0
    for stay in pending_stays:
        if stay.room_charge_total is None:
            continue
        collected = stay.payments.filter(status=Payment.Status.COLLECTED).aggregate(total=Sum('amount'))['total'] or 0
        outstanding_amount += max(stay.room_charge_total - collected, 0)

    closed_today = False
    active_property = getattr(request, 'active_property', None)
    if active_property is not None:
        closed_today = DailyClosing.objects.filter(property=active_property, business_date=today).exists()

    trend_days = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    revenue_by_day = {
        row['paid_at__date']: row['total']
        for row in payments.filter(
            paid_at__date__gte=trend_days[0], paid_at__date__lte=today, status=Payment.Status.COLLECTED,
        ).values('paid_at__date').annotate(total=Sum('amount'))
    }
    revenue_trend_labels = [day.strftime('%d %b') for day in trend_days]
    revenue_trend_values = [float(revenue_by_day.get(day, 0)) for day in trend_days]

    context = {
        'payments': payments[:20],
        'expenses': expenses[:20],
        'closings': closings[:10],
        'today_revenue': today_revenue,
        'today_expenses': today_expenses,
        'net_today': today_revenue - today_expenses,
        'month_revenue': month_revenue,
        'month_expenses': month_expenses,
        'outstanding_amount': outstanding_amount,
        'closed_today': closed_today,
        'pending_payments': pending_stays.count(),
        'voided_payments': payments.filter(status=Payment.Status.VOID).count(),
        'refunds': payments.filter(status=Payment.Status.REFUNDED).aggregate(total=Sum('amount'))['total'] or 0,
        'revenue_trend_labels': revenue_trend_labels,
        'revenue_trend_values': revenue_trend_values,
    }
    return render(request, 'finance/dashboard.html', context)


@role_required(*FINANCE_ROLES, require_property=True)
def add_payment(request):
    property_obj = request.active_property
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


@role_required(*FINANCE_ROLES, require_property=True)
def add_expense(request):
    property_obj = request.active_property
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


def _ledger_totals_for_date(property_obj, business_date):
    """Compute cash/UPI/card/expense totals straight from the ledger."""
    collected = Payment.objects.filter(
        property=property_obj, status=Payment.Status.COLLECTED, paid_at__date=business_date,
    )
    method_totals = {
        row['method']: row['total']
        for row in collected.values('method').annotate(total=Sum('amount'))
    }
    expense_total = Expense.objects.filter(
        property=property_obj, spent_at__date=business_date,
    ).aggregate(total=Sum('amount'))['total'] or 0
    return {
        'cash_total': method_totals.get(Payment.Method.CASH, 0),
        'upi_total': method_totals.get(Payment.Method.UPI, 0),
        'card_total': sum(
            method_totals.get(method, 0)
            for method in (Payment.Method.CARD, Payment.Method.ONLINE)
        ),
        'expense_total': expense_total,
    }


@role_required(*FINANCE_ROLES, require_property=True)
def add_closing(request):
    property_obj = request.active_property
    form = DailyClosingForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        business_date = form.cleaned_data['business_date']
        ledger_totals = _ledger_totals_for_date(property_obj, business_date)
        closing, _created = DailyClosing.objects.update_or_create(
            property=property_obj,
            business_date=business_date,
            defaults={
                **ledger_totals,
                'counted_cash_total': form.cleaned_data.get('counted_cash_total'),
                'notes': form.cleaned_data.get('notes', ''),
                'closed_by': request.user,
            },
        )
        log_action(request, 'finance.daily_closing', obj=closing, property=property_obj, metadata={
            **{k: str(v) for k, v in ledger_totals.items()},
            'cash_variance': str(closing.cash_variance) if closing.cash_variance is not None else None,
        })
        if closing.cash_variance:
            messages.warning(request, f'Daily closing saved with a cash variance of ₹{closing.cash_variance}.')
        else:
            messages.success(request, 'Daily closing saved.')
        return redirect('finance:dashboard')
    return render(request, 'finance/closing_form.html', {'form': form})


@role_required(*FINANCE_ROLES)
def payment_list(request):
    payments = scope_queryset(request, Payment.objects.select_related('guest', 'stay', 'property', 'collected_by'))
    method = request.GET.get('method', '')
    status = request.GET.get('status', '')
    date_from = request.GET.get('from', '')
    date_to = request.GET.get('to', '')
    if method:
        payments = payments.filter(method=method)
    if status:
        payments = payments.filter(status=status)
    if date_from:
        payments = payments.filter(paid_at__date__gte=date_from)
    if date_to:
        payments = payments.filter(paid_at__date__lte=date_to)
    return render(request, 'finance/payment_list.html', {
        'payments': paginate(request, payments, per_page=30),
        'method': method,
        'status': status,
        'date_from': date_from,
        'date_to': date_to,
        'method_choices': Payment.Method.choices,
        'status_choices': Payment.Status.choices,
        'total_amount': payments.aggregate(total=Sum('amount'))['total'] or 0,
    })


@role_required(*FINANCE_ROLES)
def payment_export(request):
    payments = scope_queryset(request, Payment.objects.select_related('guest', 'stay', 'property', 'collected_by'))
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="dormer_payments.csv"'
    writer = csv.writer(response)
    writer.writerow(['date', 'guest', 'amount', 'method', 'status', 'reference', 'collected_by'])
    for payment in payments:
        writer.writerow([
            payment.paid_at.strftime('%Y-%m-%d %H:%M'),
            payment.guest.name if payment.guest else '',
            payment.amount,
            payment.get_method_display(),
            payment.get_status_display(),
            payment.reference,
            payment.collected_by.get_username() if payment.collected_by else '',
        ])
    return response


@role_required(*FINANCE_ROLES)
def payment_detail(request, pk):
    payment = get_object_or_404(scope_queryset(request, Payment.objects.select_related('guest', 'stay', 'property', 'collected_by')), pk=pk)
    void_form = VoidPaymentForm()
    return render(request, 'finance/payment_detail.html', {'payment': payment, 'void_form': void_form})


@role_required(*FINANCE_ROLES)
@require_POST
def payment_void(request, pk):
    payment = get_object_or_404(scope_queryset(request, Payment.objects.select_related('property')), pk=pk)
    form = VoidPaymentForm(request.POST)
    if payment.status != Payment.Status.COLLECTED:
        messages.error(request, 'Only collected payments can be voided.')
        return redirect('finance:payment_detail', pk=payment.pk)
    if not form.is_valid():
        messages.error(request, 'A reason is required to void a payment.')
        return redirect('finance:payment_detail', pk=payment.pk)
    payment.status = Payment.Status.VOID
    payment.void_reason = form.cleaned_data['reason']
    payment.save(update_fields=['status', 'void_reason'])
    log_action(request, 'finance.payment_voided', obj=payment, property=payment.property, metadata={'reason': payment.void_reason})
    messages.success(request, 'Payment voided.')
    return redirect('finance:payment_detail', pk=payment.pk)


@role_required(*FINANCE_ROLES)
def expense_list(request):
    expenses = scope_queryset(request, Expense.objects.select_related('property', 'recorded_by'))
    category = request.GET.get('category', '')
    date_from = request.GET.get('from', '')
    date_to = request.GET.get('to', '')
    if category:
        expenses = expenses.filter(category=category)
    if date_from:
        expenses = expenses.filter(spent_at__date__gte=date_from)
    if date_to:
        expenses = expenses.filter(spent_at__date__lte=date_to)
    return render(request, 'finance/expense_list.html', {
        'expenses': paginate(request, expenses, per_page=30),
        'category': category,
        'date_from': date_from,
        'date_to': date_to,
        'category_choices': Expense.Category.choices,
        'total_amount': expenses.aggregate(total=Sum('amount'))['total'] or 0,
    })


@role_required(*FINANCE_ROLES)
def expense_export(request):
    expenses = scope_queryset(request, Expense.objects.select_related('property', 'recorded_by'))
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="dormer_expenses.csv"'
    writer = csv.writer(response)
    writer.writerow(['date', 'paid_to', 'category', 'amount', 'method', 'recorded_by'])
    for expense in expenses:
        writer.writerow([
            expense.spent_at.strftime('%Y-%m-%d %H:%M'),
            expense.paid_to,
            expense.get_category_display(),
            expense.amount,
            expense.get_method_display(),
            expense.recorded_by.get_username() if expense.recorded_by else '',
        ])
    return response


@role_required(*FINANCE_ROLES)
def closing_list(request):
    closings = scope_queryset(request, DailyClosing.objects.select_related('property', 'closed_by'))
    date_from = request.GET.get('from', '')
    date_to = request.GET.get('to', '')
    if date_from:
        closings = closings.filter(business_date__gte=date_from)
    if date_to:
        closings = closings.filter(business_date__lte=date_to)
    return render(request, 'finance/closing_list.html', {
        'closings': paginate(request, closings, per_page=30),
        'date_from': date_from,
        'date_to': date_to,
    })
