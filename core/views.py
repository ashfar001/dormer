from collections import Counter
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.conf import settings
from django.core.cache import cache
from django.db.models import Count, F, Q, Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.models import AuditLog
from audit.utils import log_action
from accounts.models import StaffProfile
from accounts.permissions import Role, is_global_admin, role_required, scope_queryset
from bookings.models import Booking
from finance.models import Payment
from guests.models import GuestCheckinSession, GuestStay, GuestStayNote
from guests.services import throttled_expire_pending_sessions
from inventory.models import GuestPurchase, InventoryItem
from properties.availability import beds_now
from properties.models import Bed, MaintenanceTicket, Property, Room

from .dates import parse_day
from .pagination import paginate
from .staff_dashboard import build_context as build_staff_dashboard

ALL_STAFF_ROLES = (Role.RECEPTIONIST, Role.ACCOUNTANT, Role.STAFF, Role.MANAGER)
OPS_ROLES = (Role.RECEPTIONIST,)
MAINTENANCE_ROLES = (Role.RECEPTIONIST, Role.STAFF)
# Roles that get the mobile-first personal staff dashboard instead of the
# full operational one. Admins keep the wide `core/home.html` board.
# Accountants are deliberately excluded — their home is the Finance
# dashboard (see `home()` below), not the attendance-first mobile card,
# since accounting work isn't tied to being on-site every shift.
STAFF_DASHBOARD_ROLES = (Role.RECEPTIONIST, Role.STAFF, Role.MANAGER)


def health(request):
    return JsonResponse({'status': 'ok'})


@login_required
def no_property(request):
    return render(request, 'core/no_property.html')


@login_required
@require_POST
def switch_property(request):
    from django.utils.http import url_has_allowed_host_and_scheme

    from accounts.permissions import ACTIVE_PROPERTY_SESSION_KEY

    if is_global_admin(request.user):
        property_id = request.POST.get('property_id')
        if property_id and property_id.isdigit():
            request.session[ACTIVE_PROPERTY_SESSION_KEY] = int(property_id)
        else:
            request.session.pop(ACTIVE_PROPERTY_SESSION_KEY, None)
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or ''
    # Only an address on this site: redirect() would take a bare word for a view name.
    if not next_url.startswith(('/', 'http')) or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        next_url = 'core:home'
    return redirect(next_url)


def terms(request):
    return render(request, 'core/terms.html')


def privacy(request):
    return render(request, 'core/privacy.html')


def _dashboard_metrics(request):
    today = timezone.localdate()
    sessions = scope_queryset(request, GuestCheckinSession.objects.select_related('guest', 'property').prefetch_related('live_photos').pending())
    stays = scope_queryset(request, GuestStay.objects.select_related('guest', 'property', 'bed', 'bed__room'))
    beds = scope_queryset(request, Bed.objects.select_related('room', 'room__property'), field='room__property')
    activity = scope_queryset(request, AuditLog.objects.select_related('actor', 'property'))
    payments = scope_queryset(request, Payment.objects.select_related('property'))
    bookings = scope_queryset(request, Booking.objects.select_related('guest', 'property'))
    low_stock = scope_queryset(request, InventoryItem.objects.select_related('property').filter(is_active=True))
    notes = scope_queryset(
        request,
        GuestStayNote.objects.select_related('stay', 'stay__guest', 'stay__bed', 'stay__bed__room', 'created_by'),
        field='stay__property',
    )

    bed_counts = Counter(beds_now(beds).values())
    total_beds_count = sum(bed_counts.values())
    occupied_beds_count = bed_counts.get(Bed.Status.OCCUPIED, 0)
    occupancy_percent = round((occupied_beds_count / total_beds_count) * 100) if total_beds_count else 0
    pending_reception = sessions.filter(status=GuestCheckinSession.Status.PENDING_RECEPTION)
    today_arrivals = bookings.filter(check_in_date=today).exclude(status__in=[Booking.Status.CANCELLED, Booking.Status.NO_SHOW])[:5]
    in_house = stays.filter(status=GuestStay.Status.APPROVED)
    really_stayed = stays.filter(status__in=GuestStay.COUNTED_STATUSES)
    today_checkouts = in_house.filter(checkout_date=today).select_related('guest', 'bed', 'bed__room')[:5]
    pending_payment_count = in_house.filter(payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL]).count()
    overdue_payment_count = in_house.filter(checkout_date__lt=today, payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL]).count()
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
        'active_stays_count': in_house.count(),
        'today_checkins_count': really_stayed.filter(check_in_date=today).count(),
        'today_checkouts_count': really_stayed.filter(checkout_date=today).count(),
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


def _with_bed_counts(rooms):
    rooms = list(rooms.prefetch_related('beds'))
    now = beds_now([bed for room in rooms for bed in room.beds.all()])
    for room in rooms:
        counts = Counter(now[bed.pk] for bed in room.beds.all())
        for status in ('occupied', 'available', 'reserved', 'cleaning', 'maintenance'):
            setattr(room, f'{status}_count', counts[status])
    return rooms


def _dashboard_trends(request, today):
    """Extra, more expensive dashboard context (7/30-day trends, room board,
    recent purchases) — split out from `_dashboard_metrics` so the 20s-cached
    polling endpoint doesn't pay for it on every tick."""
    sessions_all = scope_queryset(request, GuestCheckinSession.objects.all())
    stays = scope_queryset(request, GuestStay.objects.filter(status__in=GuestStay.COUNTED_STATUSES))
    payments = scope_queryset(request, Payment.objects.filter(status=Payment.Status.COLLECTED))
    rooms = scope_queryset(
        request,
        Room.objects.filter(is_active=True).annotate(
            capacity=Count('beds'),
        ),
    )
    purchases = scope_queryset(
        request,
        GuestPurchase.objects.select_related('guest', 'staff').prefetch_related('items__product'),
    )
    activity = scope_queryset(request, AuditLog.objects.select_related('actor', 'property'))

    week = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    month = [today - timedelta(days=offset) for offset in range(29, -1, -1)]

    def series(queryset, date_field, days, amount=False):
        start, end = days[0], days[-1]
        agg = Sum('amount') if amount else Count('id')
        rows = queryset.filter(**{f'{date_field}__gte': start, f'{date_field}__lte': end}).values(date_field).annotate(total=agg)
        by_day = {row[date_field]: row['total'] for row in rows}
        if amount:
            return [float(by_day.get(day) or 0) for day in days]
        return [int(by_day.get(day) or 0) for day in days]

    revenue_week = series(payments, 'paid_at__date', week, amount=True)
    revenue_month = series(payments, 'paid_at__date', month, amount=True)
    checkins_week = series(stays, 'check_in_date', week)
    checkouts_week = series(stays, 'checkout_date', week)
    verifications_week = series(sessions_all, 'created_at__date', week)

    yesterday = today - timedelta(days=1)
    method_totals = {
        row['method']: row['total']
        for row in payments.filter(paid_at__date=today).values('method').annotate(total=Sum('amount'))
    }
    payments_by_method = [
        {'label': label, 'amount': float(method_totals.get(value, 0) or 0)}
        for value, label in Payment.Method.choices
    ]
    revenue_today_total = sum(row['amount'] for row in payments_by_method) or 1

    return {
        'rooms_status': _with_bed_counts(rooms.order_by('name')[:12]),
        'rooms_status_total': rooms.count(),
        'recent_purchases': purchases.filter(created_at__date=today).order_by('-created_at')[:8],
        'today_activity': [
            setattr(event, 'label', action_label(event.action)) or event
            for event in activity.filter(created_at__date=today).order_by('-created_at')[:8]
        ],
        'revenue_week_labels': [day.strftime('%d %b') for day in week],
        'revenue_week': revenue_week,
        'revenue_month_labels': [day.strftime('%d %b') for day in month],
        'revenue_month': revenue_month,
        'checkins_week': checkins_week,
        'checkouts_week': checkouts_week,
        'verifications_week': verifications_week,
        'payments_by_method': payments_by_method,
        'revenue_today_total': revenue_today_total,
        'revenue_yesterday': revenue_week[-2] if len(revenue_week) > 1 else 0,
        'checkins_yesterday': checkins_week[-2] if len(checkins_week) > 1 else 0,
        'checkouts_yesterday': checkouts_week[-2] if len(checkouts_week) > 1 else 0,
        'verifications_yesterday': verifications_week[-2] if len(verifications_week) > 1 else 0,
    }


# Friendlier wording for the audit actions staff see most on the dashboard;
# anything else falls back to a tidied-up version of the code.
ACTION_LABELS = {
    'checkin.approved': 'Check-in approved',
    'checkin.rejected': 'Check-in rejected',
    'checkin.desk_initiated': 'Desk check-in started',
    'stay.checked_out': 'Guest checked out',
    'stay.extended': 'Stay extended',
    'stay.room_changed': 'Room changed',
    'stay.note_added': 'Stay note added',
    'finance.payment_collected': 'Payment collected',
    'finance.payment_voided': 'Payment voided',
    'finance.expense_recorded': 'Expense recorded',
    'inventory.guest_purchase': 'POS sale',
    'inventory.open_bill_add': 'Added to open bill',
    'inventory.open_bill_settled': 'Open bill settled',
    'guest.details_submitted': 'Guest details submitted',
    'guest.id_uploaded': 'ID uploaded',
    'guest.live_photo_captured': 'Live photo captured',
    'secure.document_viewed': 'ID document viewed',
    'secure.live_photo_viewed': 'Live photo viewed',
    'booking.checkin_started': 'Booking check-in started',
    'booking.cancelled': 'Booking cancelled',
    'booking.no_show': 'Booking marked no-show',
    'properties.bed_status_changed': 'Bed status changed',
    'auth.denied': 'Access denied',
}


def action_label(action):
    if action in ACTION_LABELS:
        return ACTION_LABELS[action]
    return action.rsplit('.', 1)[-1].replace('_', ' ').capitalize()


ANALYTICS_DAYS = 90


def _dashboard_analytics(request, today):
    """Per-day series for the dashboard's Performance section.

    Everything is sent for the last ANALYTICS_DAYS days (revenue for twice
    that, so any range can be compared with the period before it) and the
    page re-slices it client-side for the 7/30/90-day filter — one render,
    no refetch, and every chart and total always agree on the same slice.
    """
    days = [today - timedelta(days=offset) for offset in range(ANALYTICS_DAYS - 1, -1, -1)]
    revenue_days = [today - timedelta(days=offset) for offset in range(ANALYTICS_DAYS * 2 - 1, -1, -1)]
    start = days[0]
    index = {day: i for i, day in enumerate(days)}

    payments = scope_queryset(request, Payment.objects.filter(status=Payment.Status.COLLECTED))
    revenue_rows = payments.filter(paid_at__date__gte=revenue_days[0]).values('paid_at__date').annotate(total=Sum('amount'))
    revenue_by_day = {row['paid_at__date']: float(row['total'] or 0) for row in revenue_rows}
    pos_payment_ids = GuestPurchase.objects.filter(payment__isnull=False).values('payment_id')
    pos_rows = (
        payments.filter(paid_at__date__gte=start, pk__in=pos_payment_ids)
        .values('paid_at__date').annotate(total=Sum('amount'))
    )
    pos_by_day = {row['paid_at__date']: float(row['total'] or 0) for row in pos_rows}

    method_labels = dict(Payment.Method.choices)
    by_method = {label: [0.0] * len(days) for label in method_labels.values()}
    for row in payments.filter(paid_at__date__gte=start).values('paid_at__date', 'method').annotate(total=Sum('amount')):
        if row['paid_at__date'] in index:
            by_method[method_labels.get(row['method'], row['method'])][index[row['paid_at__date']]] = float(row['total'] or 0)

    counted = [GuestStay.Status.APPROVED, GuestStay.Status.CHECKED_OUT]
    stays = scope_queryset(request, GuestStay.objects.filter(status__in=counted))
    checkins = [0] * len(days)
    for row in stays.filter(check_in_date__gte=start, check_in_date__lte=today).values('check_in_date').annotate(total=Count('id')):
        checkins[index[row['check_in_date']]] = row['total']
    checkouts = [0] * len(days)
    checkout_rows = (
        stays.filter(status=GuestStay.Status.CHECKED_OUT, checked_out_at__date__gte=start)
        .values('checked_out_at__date').annotate(total=Count('id'))
    )
    for row in checkout_rows:
        if row['checked_out_at__date'] in index:
            checkouts[index[row['checked_out_at__date']]] = row['total']

    source_labels = dict(GuestCheckinSession.BookingSource.choices)
    by_source = {}
    source_rows = (
        stays.filter(check_in_date__gte=start, check_in_date__lte=today)
        .values('check_in_date', 'booking_source').annotate(total=Count('id'))
    )
    for row in source_rows:
        label = source_labels.get(row['booking_source'], row['booking_source'])
        by_source.setdefault(label, [0] * len(days))[index[row['check_in_date']]] += row['total']

    # Occupancy history: beds held by a stay each night (primary + extra
    # beds) over today's bed count — historical bed counts aren't recorded.
    total_beds = scope_queryset(request, Bed.objects.all(), field='room__property').count()
    nights = [0] * len(days)
    overlapping = (
        stays.filter(check_in_date__lte=today, checkout_date__gt=start)
        .annotate(extra_bed_total=Count('extra_beds'))
        .values('check_in_date', 'checkout_date', 'checked_out_at', 'extra_bed_total')
    )
    for stay in overlapping:
        end = stay['checkout_date']
        if stay['checked_out_at']:
            end = min(end, timezone.localtime(stay['checked_out_at']).date())
        beds_held = 1 + stay['extra_bed_total']
        day = max(stay['check_in_date'], start)
        while day < end and day <= today:
            nights[index[day]] += beds_held
            day += timedelta(days=1)
    occupancy = [round(min(n / total_beds, 1) * 100, 1) if total_beds else 0 for n in nights]

    return {
        'days': [day.isoformat() for day in days],
        'revenue': [revenue_by_day.get(day, 0.0) for day in revenue_days],
        'pos_revenue': [pos_by_day.get(day, 0.0) for day in days],
        'by_method': by_method,
        'checkins': checkins,
        'checkouts': checkouts,
        'by_source': dict(sorted(by_source.items(), key=lambda item: -sum(item[1]))),
        'occupancy': occupancy,
        'total_beds': total_beds,
    }


def _room_board(request):
    """Every active room with its beds' states, for the room heat-grid."""
    rooms = scope_queryset(request, Room.objects.filter(is_active=True).prefetch_related('beds')).order_by('name')
    now = beds_now([bed for room in rooms for bed in room.beds.all()])
    return [
        {
            'name': room.name,
            'gender': room.get_dorm_gender_display(),
            'beds': [{'label': bed.label, 'status': now[bed.pk]} for bed in sorted(room.beds.all(), key=lambda b: b.label)],
        }
        for room in rooms
    ]


@role_required(*ALL_STAFF_ROLES)
def home(request):
    profile = getattr(request.user, 'staff_profile', None)
    if not request.user.is_superuser and profile is not None and profile.role == Role.ACCOUNTANT:
        return redirect('finance:dashboard')
    if not request.user.is_superuser and profile is not None and profile.role in STAFF_DASHBOARD_ROLES:
        return render(request, 'core/staff_dashboard.html', build_staff_dashboard(request, profile))
    throttled_expire_pending_sessions()  # so no card leads to a check-in that has run out
    today = timezone.localdate()
    context = _dashboard_metrics(request) | _dashboard_trends(request, today) | {
        'properties_count': Property.objects.count(),
    }
    context['revenue_week_total'] = sum(context['revenue_week'])
    context['revenue_delta'] = float(context['today_revenue']) - context['revenue_yesterday']
    context['revenue_delta_abs'] = abs(context['revenue_delta'])
    context['checkins_delta'] = context['today_checkins_count'] - context['checkins_yesterday']
    context['checkouts_delta'] = context['today_checkouts_count'] - context['checkouts_yesterday']
    context['analytics'] = _dashboard_analytics(request, today)
    # The 3D building shows one property; "all properties" keeps the plain board.
    context['show_building'] = bool(request.active_property) and Room.objects.filter(
        property=request.active_property, is_active=True).exists()
    context['room_board'] = [] if context['show_building'] else _room_board(request)
    return render(request, 'core/home.html', context)


def _dashboard_status_payload(request):
    throttled_expire_pending_sessions()
    metrics = _dashboard_metrics(request)
    return {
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
                'time': timezone.localtime(log.created_at).strftime('%H:%M'),
            }
            for log in metrics['recent_activity'][:5]
        ],
    }


@role_required(*ALL_STAFF_ROLES)
def dashboard_status(request):
    # Polled every 30s by the shell's [data-poll-url] mechanism — cache the
    # (already JSON-safe) payload for a slice of that interval so a busy
    # dashboard doesn't re-run the full metrics query set on every tick.
    property_key = request.active_property.pk if request.active_property else 'all'
    cache_key = f'dashboard_status:{property_key}'
    payload = cache.get_or_set(cache_key, lambda: _dashboard_status_payload(request), timeout=20)
    return JsonResponse(payload)


@role_required(*OPS_ROLES)
def housekeeping_page(request):
    beds = scope_queryset(request, Bed.objects.select_related('room', 'room__property'), field='room__property')
    notes = scope_queryset(
        request,
        GuestStayNote.objects.select_related('stay', 'stay__guest', 'stay__bed', 'stay__bed__room', 'created_by').filter(note_type=GuestStayNote.NoteType.CLEANING),
        field='stay__property',
    )
    now = Counter(beds_now(beds).values())
    return render(request, 'core/housekeeping.html', {
        'ready_count': now[Bed.Status.AVAILABLE],
        'cleaning_count': beds.filter(status=Bed.Status.CLEANING).count(),
        'occupied_count': now[Bed.Status.OCCUPIED],
        'inspection_count': notes.count(),
        'cleaning_beds': beds.filter(status=Bed.Status.CLEANING)[:30],
        'cleaning_notes': notes[:20],
    })


MAINTENANCE_PRIORITY_RANK = {
    MaintenanceTicket.Priority.HIGH: 0,
    MaintenanceTicket.Priority.MEDIUM: 1,
    MaintenanceTicket.Priority.LOW: 2,
}


@role_required(*MAINTENANCE_ROLES)
def maintenance_page(request):
    beds = scope_queryset(request, Bed.objects.select_related('room', 'room__property'), field='room__property')
    notes = scope_queryset(
        request,
        GuestStayNote.objects.select_related('stay', 'stay__guest', 'stay__bed', 'stay__bed__room', 'created_by').filter(note_type=GuestStayNote.NoteType.MAINTENANCE),
        field='stay__property',
    )
    tickets = scope_queryset(
        request,
        MaintenanceTicket.objects.select_related('bed', 'bed__room', 'bed__room__property', 'created_by', 'resolved_by'),
        field='bed__room__property',
    )
    open_tickets_qs = tickets.filter(status=MaintenanceTicket.Status.OPEN)
    high_priority_count = open_tickets_qs.filter(priority=MaintenanceTicket.Priority.HIGH).count()

    priority = request.GET.get('priority', '')
    if priority not in MaintenanceTicket.Priority.values:
        priority = ''
    if priority:
        open_tickets_qs = open_tickets_qs.filter(priority=priority)

    # A bed can be in Bed.Status.MAINTENANCE without a ticket (blocked
    # directly from Rooms & Beds), so attach the open ticket — priority,
    # description, reporter, a resolve action — only when one actually exists.
    open_tickets = {ticket.bed_id: ticket for ticket in open_tickets_qs}
    # A bed can also have a ticket while its guest is still in it.
    needs_work = beds.filter(
        Q(status=Bed.Status.MAINTENANCE) | Q(pk__in=tickets.filter(status=MaintenanceTicket.Status.OPEN).values('bed')))
    maintenance_beds = list(needs_work)
    if priority:
        # Filtering by priority only makes sense for beds that carry a
        # ticket of that priority — a bed blocked with no ticket has no
        # priority to match against.
        maintenance_beds = [bed for bed in maintenance_beds if bed.pk in open_tickets]
    for bed in maintenance_beds:
        bed.open_ticket = open_tickets.get(bed.pk)
    maintenance_beds.sort(
        key=lambda bed: MAINTENANCE_PRIORITY_RANK.get(bed.open_ticket.priority, 3) if bed.open_ticket else 3
    )
    maintenance_beds = maintenance_beds[:30]

    resolved_since = timezone.now() - timedelta(days=7)
    recently_resolved = list(
        tickets.filter(status=MaintenanceTicket.Status.RESOLVED, resolved_at__gte=resolved_since).order_by('-resolved_at')[:8]
    )

    return render(request, 'core/maintenance.html', {
        'open_count': needs_work.count() + notes.count(),
        'high_priority_count': high_priority_count,
        'resolved_week_count': tickets.filter(status=MaintenanceTicket.Status.RESOLVED, resolved_at__gte=resolved_since).count(),
        'maintenance_beds': maintenance_beds,
        'maintenance_notes': notes[:20],
        'recently_resolved': recently_resolved,
        'priority_filter': priority,
        'priority_choices': MaintenanceTicket.Priority.choices,
    })


@role_required()
def staff_page(request):
    staff = scope_queryset(request, StaffProfile.objects.select_related('user', 'property'))
    activity = scope_queryset(request, AuditLog.objects.select_related('actor', 'property'))
    return render(request, 'core/staff.html', {
        'can_edit_super_admins': is_global_admin(request.user),
        'staff_profiles': paginate(request, staff.order_by('user__username'), per_page=40),
        'recent_activity': activity[:30],
    })


@role_required()
def audit_logs(request):
    logs = scope_queryset(request, AuditLog.objects.select_related('actor', 'property'))
    query = request.GET.get('q', '')
    date_from = parse_day(request.GET.get('date_from'))
    date_to = parse_day(request.GET.get('date_to'))
    actor = request.GET.get('actor', '')
    property_name = request.GET.get('property', '')
    action = request.GET.get('action', '')
    if query:
        logs = logs.filter(
            Q(action__icontains=query)
            | Q(object_label__icontains=query)
            | Q(actor__username__icontains=query)
            | Q(property__name__icontains=query)
        )
    if date_from:
        logs = logs.filter(created_at__date__gte=date_from)
    if date_to:
        logs = logs.filter(created_at__date__lte=date_to)
    if actor:
        logs = logs.filter(actor__username__icontains=actor)
    if property_name:
        logs = logs.filter(property__name__icontains=property_name)
    if action:
        logs = logs.filter(action__icontains=action)
    return render(request, 'core/audit_logs.html', {
        'logs': paginate(request, logs, per_page=50),
        'query': query,
        'date_from': date_from,
        'date_to': date_to,
        'actor': actor,
        'property_name': property_name,
        'action': action,
    })


@role_required()
def settings_page(request):
    properties = scope_queryset(request, Property.objects.all(), field='pk')
    return render(request, 'core/settings.html', {'properties': properties})


@role_required()
def settings_roles(request):
    role_access = [
        (StaffProfile.Role.RECEPTIONIST, 'Reception, guest check-in/checkout, room changes, bookings, POS purchases.'),
        (StaffProfile.Role.ACCOUNTANT, 'Finance (payments, expenses, daily closing) and operational reports.'),
        (StaffProfile.Role.STAFF, 'Attendance (clock in/out, leave requests) and maintenance — general operational staff.'),
        (StaffProfile.Role.MANAGER, 'Assigns staff to properties for attendance and reviews attendance records — scoped to their own property.'),
        (StaffProfile.Role.PROPERTY_ADMIN, 'Everything above, plus staff management, settings, and audit logs — scoped to their own property.'),
        (StaffProfile.Role.SUPER_ADMIN, 'Everything, across every property.'),
    ]
    return render(request, 'core/settings_roles.html', {'role_access': role_access})


@role_required()
def settings_security(request):
    context = {
        'debug_mode': settings.DEBUG,
        'https_enforced': getattr(settings, 'SECURE_SSL_REDIRECT', False),
        'session_cookie_secure': getattr(settings, 'SESSION_COOKIE_SECURE', False),
        'csrf_cookie_secure': getattr(settings, 'CSRF_COOKIE_SECURE', False),
        'hsts_seconds': getattr(settings, 'SECURE_HSTS_SECONDS', 0),
        'allowed_hosts': settings.ALLOWED_HOSTS,
    }
    return render(request, 'core/settings_security.html', context)


@role_required()
def settings_retention(request):
    return render(request, 'core/settings_retention.html', {
        'retention_days': getattr(settings, 'GUEST_FILE_RETENTION_DAYS', 180),
    })


@role_required()
def settings_storage(request):
    return render(request, 'core/settings_storage.html', {
        'private_media_root': getattr(settings, 'PRIVATE_MEDIA_ROOT', ''),
        'media_root': getattr(settings, 'MEDIA_ROOT', ''),
        'is_hosted': getattr(settings, 'IS_HOSTED', False),
    })


@role_required(require_property=True)
def settings_system(request):
    from properties.forms import StockActionPasswordForm

    property_obj = request.active_property
    had_password = property_obj.has_stock_action_password
    form = StockActionPasswordForm(request.POST or None, property=property_obj)
    if request.method == 'POST' and form.is_valid():
        property_obj.set_stock_action_password(form.cleaned_data['new_password'])
        property_obj.save(update_fields=['stock_action_password'])
        log_action(request, 'inventory.stock_password_changed', property=property_obj)
        messages.success(
            request,
            'Stock action password changed successfully.' if had_password else 'Stock action password set successfully.',
        )
        return redirect('core:settings_system')
    return render(request, 'core/settings_system.html', {
        'form': form,
        'has_stock_password': property_obj.has_stock_action_password,
    })
