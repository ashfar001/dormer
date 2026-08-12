from django.contrib.auth.decorators import login_required
from django.conf import settings
from django.db.models import Count, F, Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone

from audit.models import AuditLog
from accounts.models import StaffProfile
from accounts.permissions import is_guest_files_admin
from bookings.models import Booking
from finance.models import Payment
from guests.models import GuestCheckinSession, GuestStay, GuestStayNote
from inventory.models import InventoryItem
from properties.models import Bed, Property


def _dashboard_metrics(user):
    today = timezone.localdate()
    staff_property = getattr(getattr(user, 'staff_profile', None), 'property', None)
    sessions = GuestCheckinSession.objects.select_related('guest', 'property').pending()
    stays = GuestStay.objects.select_related('guest', 'property', 'bed', 'bed__room')
    beds = Bed.objects.select_related('room', 'room__property')
    activity = AuditLog.objects.select_related('actor', 'property')
    payments = Payment.objects.select_related('property')
    bookings = Booking.objects.select_related('guest', 'property')
    low_stock = InventoryItem.objects.select_related('property').filter(is_active=True)
    notes = GuestStayNote.objects.select_related('stay', 'stay__guest', 'stay__bed', 'stay__bed__room', 'created_by')
    if staff_property and not user.is_superuser:
        sessions = sessions.filter(property=staff_property)
        stays = stays.filter(property=staff_property)
        beds = beds.filter(room__property=staff_property)
        activity = activity.filter(property=staff_property)
        payments = payments.filter(property=staff_property)
        bookings = bookings.filter(property=staff_property)
        low_stock = low_stock.filter(property=staff_property)
        notes = notes.filter(stay__property=staff_property)

    bed_counts = {row['status']: row['total'] for row in beds.values('status').annotate(total=Count('id'))}
    total_beds_count = beds.count()
    occupied_beds_count = bed_counts.get(Bed.Status.OCCUPIED, 0)
    occupancy_percent = round((occupied_beds_count / total_beds_count) * 100) if total_beds_count else 0
    pending_reception = sessions.filter(status=GuestCheckinSession.Status.PENDING_RECEPTION)
    today_arrivals = bookings.filter(check_in_date=today).exclude(status__in=[Booking.Status.CANCELLED, Booking.Status.NO_SHOW])[:5]
    today_checkouts = stays.filter(checkout_date=today).select_related('guest', 'bed', 'bed__room')[:5]
    pending_payment_count = stays.filter(payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL]).count()
    overdue_payment_count = stays.filter(checkout_date__lt=today, payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL]).count()
    refunds_total = payments.filter(paid_at__date=today, status=Payment.Status.REFUNDED).aggregate(total=Sum('amount'))['total'] or 0
    today_payments = payments.filter(paid_at__date=today, status=Payment.Status.COLLECTED)
    cash_collected = today_payments.filter(method=Payment.Method.CASH).aggregate(total=Sum('amount'))['total'] or 0
    online_collected = today_payments.exclude(method=Payment.Method.CASH).aggregate(total=Sum('amount'))['total'] or 0
    maintenance_notes = notes.filter(note_type=GuestStayNote.NoteType.MAINTENANCE)[:5]
    cleaning_notes = notes.filter(note_type=GuestStayNote.NoteType.CLEANING)[:5]
    total_inventory_items = low_stock.count()
    low_stock_queryset = low_stock.filter(current_stock__lte=F('low_stock_threshold'))
    out_of_stock_count = low_stock.filter(current_stock__lte=0).count()
    inventory_health_score = round(((total_inventory_items - low_stock_queryset.count()) / total_inventory_items) * 100) if total_inventory_items else 100
    housekeeping_beds = beds.filter(status__in=[Bed.Status.AVAILABLE, Bed.Status.CLEANING, Bed.Status.OCCUPIED])[:6]
    maintenance_beds = beds.filter(status=Bed.Status.MAINTENANCE)[:4]
    return {
        'pending_count': pending_reception.count(),
        'total_beds_count': total_beds_count,
        'occupancy_percent': occupancy_percent,
        'occupied_beds_count': occupied_beds_count,
        'available_beds_count': bed_counts.get(Bed.Status.AVAILABLE, 0),
        'reserved_beds_count': bed_counts.get(Bed.Status.RESERVED, 0),
        'cleaning_beds_count': bed_counts.get(Bed.Status.CLEANING, 0),
        'maintenance_beds_count': bed_counts.get(Bed.Status.MAINTENANCE, 0),
        'active_stays_count': stays.filter(status=GuestStay.Status.APPROVED).count(),
        'today_checkins_count': stays.filter(check_in_date=today).count(),
        'today_checkouts_count': stays.filter(checkout_date=today).count(),
        'today_revenue': payments.filter(paid_at__date=today, status=Payment.Status.COLLECTED).aggregate(total=Sum('amount'))['total'] or 0,
        'refunds_total': refunds_total,
        'cash_collected': cash_collected,
        'online_collected': online_collected,
        'pending_payment_count': pending_payment_count,
        'overdue_payment_count': overdue_payment_count,
        'pending_sessions': pending_reception[:8],
        'today_arrivals': today_arrivals,
        'today_checkouts': today_checkouts,
        'recent_activity': activity[:10],
        'beds': beds[:80],
        'low_stock_items': low_stock_queryset[:5],
        'low_stock_count': low_stock_queryset.count(),
        'total_inventory_items': total_inventory_items,
        'out_of_stock_count': out_of_stock_count,
        'inventory_health_score': inventory_health_score,
        'maintenance_notes': maintenance_notes,
        'cleaning_notes': cleaning_notes,
        'housekeeping_beds': housekeeping_beds,
        'maintenance_beds': maintenance_beds,
        'alerts': {
            'pending_webcam': pending_reception.filter(live_photos__isnull=True).distinct().count(),
            'reserved_beds': bed_counts.get(Bed.Status.RESERVED, 0),
            'cleaning_beds': bed_counts.get(Bed.Status.CLEANING, 0),
            'maintenance_beds': bed_counts.get(Bed.Status.MAINTENANCE, 0),
        },
    }


@login_required
def home(request):
    context = _dashboard_metrics(request.user) | {
        'properties_count': Property.objects.count(),
    }
    return render(request, 'core/home.html', context)


@login_required
def dashboard_status(request):
    metrics = _dashboard_metrics(request.user)
    return JsonResponse({
        'pending_count': metrics['pending_count'],
        'today_checkins_count': metrics['today_checkins_count'],
        'today_checkouts_count': metrics['today_checkouts_count'],
        'occupied_beds_count': metrics['occupied_beds_count'],
        'available_beds_count': metrics['available_beds_count'],
        'reserved_beds_count': metrics['reserved_beds_count'],
        'cleaning_beds_count': metrics['cleaning_beds_count'],
        'maintenance_beds_count': metrics['maintenance_beds_count'],
        'occupancy_percent': metrics['occupancy_percent'],
        'today_revenue': str(metrics['today_revenue']),
        'low_stock_count': metrics['low_stock_count'],
        'recent_activity': [
            {
                'action': log.action,
                'label': log.object_label or (log.property.name if log.property else 'System activity'),
                'time': log.created_at.strftime('%H:%M'),
            }
            for log in metrics['recent_activity'][:5]
        ],
    })


@login_required
def placeholder_page(request, title, section):
    return render(request, 'core/placeholder.html', {'title': title, 'section': section})


@login_required
def housekeeping_page(request):
    staff_property = getattr(getattr(request.user, 'staff_profile', None), 'property', None)
    beds = Bed.objects.select_related('room', 'room__property')
    notes = GuestStayNote.objects.select_related('stay', 'stay__guest', 'stay__bed', 'stay__bed__room', 'created_by').filter(note_type=GuestStayNote.NoteType.CLEANING)
    if staff_property and not request.user.is_superuser:
        beds = beds.filter(room__property=staff_property)
        notes = notes.filter(stay__property=staff_property)
    return render(request, 'core/housekeeping.html', {
        'ready_count': beds.filter(status=Bed.Status.AVAILABLE).count(),
        'cleaning_count': beds.filter(status=Bed.Status.CLEANING).count(),
        'dirty_count': beds.filter(status=Bed.Status.OCCUPIED).count(),
        'inspection_count': notes.count(),
        'cleaning_beds': beds.filter(status=Bed.Status.CLEANING)[:30],
        'cleaning_notes': notes[:20],
    })


@login_required
def maintenance_page(request):
    staff_property = getattr(getattr(request.user, 'staff_profile', None), 'property', None)
    beds = Bed.objects.select_related('room', 'room__property')
    notes = GuestStayNote.objects.select_related('stay', 'stay__guest', 'stay__bed', 'stay__bed__room', 'created_by').filter(note_type=GuestStayNote.NoteType.MAINTENANCE)
    if staff_property and not request.user.is_superuser:
        beds = beds.filter(room__property=staff_property)
        notes = notes.filter(stay__property=staff_property)
    return render(request, 'core/maintenance.html', {
        'open_count': beds.filter(status=Bed.Status.MAINTENANCE).count() + notes.count(),
        'maintenance_beds': beds.filter(status=Bed.Status.MAINTENANCE)[:30],
        'maintenance_notes': notes[:20],
    })


@login_required
def staff_page(request):
    staff_property = getattr(getattr(request.user, 'staff_profile', None), 'property', None)
    staff = StaffProfile.objects.select_related('user', 'property')
    activity = AuditLog.objects.select_related('actor', 'property')
    if staff_property and not request.user.is_superuser:
        staff = staff.filter(property=staff_property)
        activity = activity.filter(property=staff_property)
    return render(request, 'core/staff.html', {
        'staff_profiles': staff[:80],
        'recent_activity': activity[:30],
    })


@login_required
def audit_logs(request):
    logs = AuditLog.objects.select_related('actor', 'property')
    staff_property = getattr(getattr(request.user, 'staff_profile', None), 'property', None)
    if staff_property and not request.user.is_superuser:
        logs = logs.filter(property=staff_property)
    query = request.GET.get('q', '')
    if query:
        logs = logs.filter(
            Q(action__icontains=query)
            | Q(object_label__icontains=query)
            | Q(actor__username__icontains=query)
            | Q(property__name__icontains=query)
        )
    return render(request, 'core/audit_logs.html', {'logs': logs[:150], 'query': query})


@login_required
def settings_page(request):
    staff_property = getattr(getattr(request.user, 'staff_profile', None), 'property', None)
    properties = Property.objects.all()
    staff = StaffProfile.objects.select_related('user', 'property')
    if staff_property and not request.user.is_superuser:
        properties = properties.filter(pk=staff_property.pk)
        staff = staff.filter(property=staff_property)
    return render(request, 'core/settings.html', {
        'properties': properties,
        'staff_profiles': staff[:80],
        'retention_days': getattr(settings, 'GUEST_FILE_RETENTION_DAYS', 180),
        'private_media_root': getattr(settings, 'PRIVATE_MEDIA_ROOT', ''),
        'can_view_guest_files': is_guest_files_admin(request.user),
    })
