from django.contrib.auth.decorators import login_required
from django.db.models import Count, Sum
from django.shortcuts import render
from django.utils import timezone

from finance.models import Expense, Payment
from guests.models import GuestStay
from inventory.models import InventoryItem
from integrations.models import AIReportInsight
from properties.models import Bed


def _staff_property(user):
    profile = getattr(user, 'staff_profile', None)
    return getattr(profile, 'property', None)


@login_required
def dashboard(request):
    property_obj = _staff_property(request.user)
    beds = Bed.objects.select_related('room', 'room__property')
    stays = GuestStay.objects.select_related('property')
    payments = Payment.objects.select_related('property')
    expenses = Expense.objects.select_related('property')
    items = InventoryItem.objects.select_related('property')
    insights = AIReportInsight.objects.select_related('property')
    if property_obj and not request.user.is_superuser:
        beds = beds.filter(room__property=property_obj)
        stays = stays.filter(property=property_obj)
        payments = payments.filter(property=property_obj)
        expenses = expenses.filter(property=property_obj)
        items = items.filter(property=property_obj)
        insights = insights.filter(property=property_obj)
    today = timezone.localdate()
    context = {
        'bed_status': beds.values('status').annotate(total=Count('id')).order_by('status'),
        'occupancy_total': beds.count(),
        'active_stays': stays.filter(status=GuestStay.Status.APPROVED).count(),
        'today_revenue': payments.filter(paid_at__date=today, status=Payment.Status.COLLECTED).aggregate(total=Sum('amount'))['total'] or 0,
        'today_expenses': expenses.filter(spent_at__date=today).aggregate(total=Sum('amount'))['total'] or 0,
        'low_stock_count': len([item for item in items if item.is_low_stock]),
        'today_checkins': stays.filter(check_in_date=today).count(),
        'today_checkouts': stays.filter(checkout_date=today).count(),
        'insights': insights[:6],
    }
    return render(request, 'reports/dashboard.html', context)
