import datetime
from collections import OrderedDict, defaultdict

from django.contrib import messages
from django.db.models import Count, ProtectedError, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from audit.utils import log_action

from .forms import BedForm, BedStatusForm, MaintenanceTicketForm, PropertyForm, RoomForm
from .models import Bed, MaintenanceTicket, Property, Room, RoomType

# Number of date columns the Stay Calendar renders per page — a display
# window, not a stored/derived model concept, so it lives here rather than
# on any model. The view picker (Week / 14 Days / Month) chooses one of
# these; 14 days is the default because it gives reception a useful
# operational window without the horizontal scroll a full month needs.
STAY_CALENDAR_WINDOW_CHOICES = {7: 'Week', 14: '14 Days', 30: 'Month'}
STAY_CALENDAR_WINDOW_DAYS = 14

# Matches core.views.MAINTENANCE_ROLES — the Maintenance page's "Create
# ticket" button is only shown to these roles, so the view it posts to must
# accept the same set.
MAINTENANCE_ROLES = (Role.RECEPTIONIST, Role.STAFF)


def _bed_management_context(request):
    """Shared context for the Bed Map / Rooms table — now rendered as a
    collapsible section at the bottom of the Stay Calendar page rather than
    its own route. Kept as a helper so both the calendar view and (if ever
    needed again) a standalone render can share one source of truth.
    """
    rooms = scope_queryset(request, Room.objects.prefetch_related('beds').select_related('property', 'floor', 'room_type').annotate(
        capacity=Count('beds'),
        occupied_count=Count('beds', filter=Q(beds__status=Bed.Status.OCCUPIED)),
        available_count=Count('beds', filter=Q(beds__status=Bed.Status.AVAILABLE)),
        cleaning_count=Count('beds', filter=Q(beds__status=Bed.Status.CLEANING)),
        maintenance_count=Count('beds', filter=Q(beds__status=Bed.Status.MAINTENANCE)),
        reserved_count=Count('beds', filter=Q(beds__status=Bed.Status.RESERVED)),
        blocked_count=Count('beds', filter=Q(beds__status=Bed.Status.BLOCKED)),
    ))
    beds = scope_queryset(request, Bed.objects.select_related('room', 'room__property'), field='room__property')
    bed_counts = {row['status']: row['total'] for row in beds.values('status').annotate(total=Count('id'))}
    return {
        'bed_mgmt_rooms': rooms,
        'total_beds': beds.count(),
        'available_beds': bed_counts.get(Bed.Status.AVAILABLE, 0),
        'occupied_beds': bed_counts.get(Bed.Status.OCCUPIED, 0),
        'cleaning_beds': bed_counts.get(Bed.Status.CLEANING, 0),
        'maintenance_beds': bed_counts.get(Bed.Status.MAINTENANCE, 0),
        'reserved_beds': bed_counts.get(Bed.Status.RESERVED, 0),
        'blocked_beds': bed_counts.get(Bed.Status.BLOCKED, 0),
        'bed_status_choices': Bed.Status.choices,
    }


@role_required(Role.RECEPTIONIST)
def rooms_beds(request):
    # The Bed Map/Rooms table now lives at the bottom of the Stay Calendar
    # page as a collapsible section — this route stays live (many templates
    # link `properties:rooms_beds`) but just forwards there instead of
    # rendering its own page.
    return redirect(reverse('properties:stay_calendar') + '#bed-management')


@role_required(Role.RECEPTIONIST)
def stay_calendar(request):
    """Bed-level Stay Calendar: reads GuestStay (bed FK, date range,
    booking_source, status) as its source of truth — the room-level
    Booking model has no bed assignment and is not what a bed capsule
    should be drawn from.
    """
    from guests.models import GuestStay

    today = timezone.localdate()
    try:
        start_date = datetime.date.fromisoformat(request.GET.get('start_date', ''))
    except ValueError:
        start_date = today
    try:
        window_days = int(request.GET.get('days', STAY_CALENDAR_WINDOW_DAYS))
    except ValueError:
        window_days = STAY_CALENDAR_WINDOW_DAYS
    if window_days not in STAY_CALENDAR_WINDOW_CHOICES:
        window_days = STAY_CALENDAR_WINDOW_DAYS
    end_date = start_date + datetime.timedelta(days=window_days)
    dates = [start_date + datetime.timedelta(days=i) for i in range(window_days)]

    room_types = scope_queryset(request, RoomType.objects.all())
    room_type_id = request.GET.get('room_type', '')

    rooms = scope_queryset(
        request,
        Room.objects.select_related('room_type').prefetch_related('beds').annotate(
            capacity=Count('beds'),
            occupied_count=Count('beds', filter=Q(beds__status=Bed.Status.OCCUPIED)),
            available_count=Count('beds', filter=Q(beds__status=Bed.Status.AVAILABLE)),
        ),
    ).filter(is_active=True)
    if room_type_id:
        rooms = rooms.filter(room_type_id=room_type_id)
    rooms = list(rooms.order_by('room_type__name', 'name'))

    stays = GuestStay.objects.filter(
        bed__room__in=rooms,
        check_in_date__lt=end_date,
        checkout_date__gt=start_date,
    ).exclude(status=GuestStay.Status.REJECTED).select_related('guest', 'bed')

    stays_by_bed = defaultdict(list)
    for stay in stays:
        stays_by_bed[stay.bed_id].append(stay)

    grouped = OrderedDict()
    for room in rooms:
        grouped.setdefault(room.room_type, []).append(room)

    room_type_groups = []
    for rtype, rooms_in_group in grouped.items():
        room_rows = []
        for room in rooms_in_group:
            beds = list(room.beds.all())
            bed_count = len(beds)

            date_cells = []
            for d in dates:
                occupied = 0
                price = None
                for bed in beds:
                    for stay in stays_by_bed.get(bed.pk, []):
                        if stay.check_in_date <= d < stay.checkout_date:
                            occupied += 1
                            if price is None and stay.room_price is not None:
                                price = stay.room_price
                free = bed_count - occupied
                if bed_count == 0:
                    css_class = ''
                elif free <= 0:
                    css_class = 'danger-status'
                elif free <= 1:
                    css_class = 'warn'
                else:
                    css_class = 'good-status'
                date_cells.append({
                    'date': d,
                    'free': free,
                    'occupied': occupied,
                    'price': price,
                    'sold_out': bed_count > 0 and free <= 0,
                    'css_class': css_class,
                })

            bed_rows = []
            for bed in beds:
                bed_stays = sorted(stays_by_bed.get(bed.pk, []), key=lambda s: s.check_in_date)
                capsules = []
                for index, stay in enumerate(bed_stays):
                    start_idx = max((stay.check_in_date - start_date).days, 0)
                    end_idx = min((stay.checkout_date - start_date).days, window_days)
                    span = end_idx - start_idx
                    if span <= 0:
                        continue
                    overlap = any(
                        other is not stay and other.check_in_date < stay.checkout_date and other.checkout_date > stay.check_in_date
                        for other in bed_stays
                    )
                    capsules.append({
                        'stay': stay,
                        'col_start': start_idx + 1,
                        'span': span,
                        'partial_left': stay.check_in_date < start_date,
                        'partial_right': stay.checkout_date > end_date,
                        'overlap': overlap,
                    })
                bed_rows.append({'bed': bed, 'capsules': capsules})

            room_rows.append({'room': room, 'bed_count': bed_count, 'date_cells': date_cells, 'bed_rows': bed_rows})

        # One free-beds count per date for the whole room type — the daily
        # availability strip under its group header. Summed straight from
        # the per-room date_cells above, so it can never disagree with the
        # bars/flags drawn underneath it.
        type_availability = []
        for i, d in enumerate(dates):
            free = sum(row['date_cells'][i]['free'] for row in room_rows)
            capacity = sum(row['bed_count'] for row in room_rows)
            type_availability.append({'date': d, 'free': free, 'sold_out': capacity > 0 and free <= 0})

        room_type_groups.append({'room_type': rtype, 'rooms': room_rows, 'availability': type_availability})

    context = {
        'active_tab': request.GET.get('tab', 'calendar'),
        'dates': dates,
        'start_date': start_date,
        'end_date': end_date - datetime.timedelta(days=1),
        'prev_start': start_date - datetime.timedelta(days=window_days),
        'next_start': start_date + datetime.timedelta(days=window_days),
        'today': today,
        'room_types': room_types,
        'room_type_id': room_type_id,
        'room_type_groups': room_type_groups,
        'window_days': window_days,
        'window_choices': sorted(STAY_CALENDAR_WINDOW_CHOICES.items()),
        'arrivals_today': stays.filter(check_in_date=today).count(),
        'departures_today': stays.filter(checkout_date=today).count(),
    }
    context.update(_bed_management_context(request))
    context['occupancy_percent'] = round((context['occupied_beds'] / context['total_beds']) * 100) if context['total_beds'] else 0
    return render(request, 'properties/stay_calendar.html', context)


@role_required(require_property=True)
def add_room(request):
    property_obj = request.active_property
    form = RoomForm(request.POST or None, property=property_obj)
    if request.method == 'POST' and form.is_valid():
        room = form.save()
        log_action(request, 'properties.room_created', obj=room, property=property_obj)
        messages.success(request, f'Room {room.name} added.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    return render(request, 'properties/room_form.html', {'form': form, 'title': 'Add Room'})


@role_required(require_property=True)
def edit_room(request, pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=pk)
    form = RoomForm(request.POST or None, property=room.property, instance=room)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'properties.room_updated', obj=room, property=room.property)
        messages.success(request, f'Room {room.name} updated.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    return render(request, 'properties/room_form.html', {'form': form, 'title': f'Edit Room — {room.name}'})


@role_required(require_property=True)
def add_bed(request, room_pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=room_pk)
    form = BedForm(request.POST or None, room=room)
    if request.method == 'POST' and form.is_valid():
        bed = form.save()
        log_action(request, 'properties.bed_created', obj=bed, property=room.property)
        messages.success(request, f'Bed {bed.label} added to {room.name}.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    return render(request, 'properties/bed_form.html', {'form': form, 'room': room, 'title': f'Add Bed — {room.name}'})


@role_required(require_property=True)
def edit_bed(request, pk):
    bed = get_object_or_404(scope_queryset(request, Bed.objects.select_related('room'), field='room__property'), pk=pk)
    form = BedForm(request.POST or None, room=bed.room, instance=bed)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'properties.bed_updated', obj=bed, property=bed.room.property)
        messages.success(request, f'Bed {bed.label} updated.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    return render(request, 'properties/bed_form.html', {'form': form, 'room': bed.room, 'bed': bed, 'title': f'Edit Bed — {bed.room.name} / {bed.label}'})


@role_required(require_property=True)
@require_POST
def delete_bed(request, pk):
    bed = get_object_or_404(scope_queryset(request, Bed.objects.select_related('room'), field='room__property'), pk=pk)
    if bed.status in (Bed.Status.OCCUPIED, Bed.Status.RESERVED):
        messages.error(request, f'Cannot delete {bed.room.name} / {bed.label} — it is currently {bed.get_status_display().lower()}. Check the guest out first.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    room, label = bed.room, bed.label
    try:
        bed.delete()
    except ProtectedError:
        messages.error(request, f'Cannot delete {room.name} / {label} — it has past stay history on record.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    log_action(request, 'properties.bed_deleted', property=room.property, metadata={'room': room.name, 'label': label})
    messages.success(request, f'Bed {room.name} / {label} deleted.')
    return redirect(reverse('properties:stay_calendar') + '#bed-management')


@role_required(require_property=True)
@require_POST
def delete_room(request, pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=pk)
    occupied = room.beds.filter(status__in=[Bed.Status.OCCUPIED, Bed.Status.RESERVED]).exists()
    if occupied:
        messages.error(request, f'Cannot delete {room.name} — it has an occupied or reserved bed. Check the guest out first.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    name, property_obj = room.name, room.property
    try:
        room.delete()
    except ProtectedError:
        messages.error(request, f'Cannot delete {name} — one of its beds has past stay history on record.')
        return redirect(reverse('properties:stay_calendar') + '#bed-management')
    log_action(request, 'properties.room_deleted', property=property_obj, metadata={'room': name})
    messages.success(request, f'Room {name} deleted.')
    return redirect(reverse('properties:stay_calendar') + '#bed-management')


def _bed_management_response(request, notice):
    """Shared tail for the bed-status views. The Bed Map's forms fetch()
    these endpoints in place (see data-partial-swap on .bed-management-body
    in stay_calendar.html) so changing a bed's status updates the panel
    without reloading the page, losing scroll position, or re-collapsing
    the section — for that path we re-render the fragment directly with an
    inline notice. A plain (non-JS) form submission still gets the classic
    messages + redirect so it degrades gracefully.
    """
    level, text = notice
    if request.headers.get('X-Requested-With') == 'fetch':
        context = _bed_management_context(request)
        context['notice'] = {'level': level, 'text': text}
        return render(request, 'properties/partials/bed_management.html', context)
    getattr(messages, level)(request, text)
    return redirect(reverse('properties:stay_calendar') + '#bed-management')


@role_required(Role.RECEPTIONIST)
@require_POST
def set_bed_status(request, pk):
    bed = get_object_or_404(scope_queryset(request, Bed.objects.select_related('room'), field='room__property'), pk=pk)
    form = BedStatusForm(request.POST)
    if form.is_valid():
        bed.status = form.cleaned_data['status']
        if bed.status != Bed.Status.RESERVED:
            bed.reserved_by_session = None
            bed.locked_until = None
        bed.save(update_fields=['status', 'reserved_by_session', 'locked_until'])
        log_action(request, 'properties.bed_status_changed', obj=bed, property=bed.room.property, metadata={'status': bed.status})
        notice = ('success', f'{bed.room.name} / {bed.label} set to {bed.get_status_display()}.')
    else:
        notice = ('error', 'Could not update that bed. Please try again.')
    return _bed_management_response(request, notice)


@role_required(Role.RECEPTIONIST)
@require_POST
def bulk_set_bed_status(request):
    bed_ids = request.POST.getlist('bed_ids')
    status = request.POST.get('status')
    if not bed_ids:
        return _bed_management_response(request, ('error', 'Select at least one bed first.'))
    if status not in Bed.Status.values:
        return _bed_management_response(request, ('error', 'Invalid status.'))

    selected = scope_queryset(request, Bed.objects.select_related('room'), field='room__property').filter(pk__in=bed_ids)
    if not selected.exists():
        return _bed_management_response(request, ('error', 'Select at least one bed first.'))

    # A guest is actually staying in an occupied bed — bulk actions can't
    # free it up by relabeling the bed; that only happens for real via
    # checkout (services.checkout_stay), same as the single-bed dropdown's
    # own status change doesn't get called from the guest-facing flow.
    # Skipping instead of rejecting the whole batch means one occupied bed
    # swept up by "select all" doesn't block updating the rest.
    occupied = list(selected.filter(status=Bed.Status.OCCUPIED).select_related('room').values_list('room__name', 'label'))
    beds = selected.exclude(status=Bed.Status.OCCUPIED)
    affected = list(beds.select_related('room').values_list('pk', 'room__name', 'label'))

    if affected:
        extra = {} if status == Bed.Status.RESERVED else {'reserved_by_session': None, 'locked_until': None}
        beds.update(status=status, **extra)
        log_action(request, 'properties.bed_status_bulk_changed', property=request.active_property, metadata={
            'beds': [f'{room} / {label}' for _, room, label in affected],
            'status': status,
        })

    status_label = dict(Bed.Status.choices).get(status, status)
    count = len(affected)
    parts = []
    if count:
        parts.append(f'{count} bed{"" if count == 1 else "s"} set to {status_label}.')
    if occupied:
        occupied_label = ', '.join(f'{room} / {label}' for room, label in occupied)
        parts.append(f'{len(occupied)} occupied bed{"" if len(occupied) == 1 else "s"} skipped ({occupied_label}) — check the guest out first.')
    level = 'success' if count else 'error'
    return _bed_management_response(request, (level, ' '.join(parts) or 'No beds were updated.'))


@role_required(*MAINTENANCE_ROLES, require_property=True)
def create_maintenance_ticket(request):
    property_obj = request.active_property
    bed_queryset = scope_queryset(
        request, Bed.objects.select_related('room').exclude(status=Bed.Status.MAINTENANCE), field='room__property'
    )
    form = MaintenanceTicketForm(request.POST or None, bed_queryset=bed_queryset)
    if request.method == 'POST' and form.is_valid():
        ticket = form.save(commit=False)
        ticket.created_by = request.user
        ticket.save()
        bed = ticket.bed
        bed.status = Bed.Status.MAINTENANCE
        bed.save(update_fields=['status'])
        log_action(request, 'properties.maintenance_ticket_created', obj=ticket, property=property_obj, metadata={'priority': ticket.priority})
        messages.success(request, f'Ticket logged for {bed.room.name} / {bed.label}.')
        return redirect('core:maintenance')
    return render(request, 'properties/maintenance_ticket_form.html', {'form': form, 'title': 'Create Maintenance Ticket'})


@role_required(*MAINTENANCE_ROLES)
@require_POST
def resolve_maintenance_ticket(request, pk):
    ticket = get_object_or_404(
        scope_queryset(request, MaintenanceTicket.objects.select_related('bed', 'bed__room'), field='bed__room__property'), pk=pk
    )
    ticket.resolve(request.user)
    log_action(request, 'properties.maintenance_ticket_resolved', obj=ticket, property=ticket.property)
    messages.success(request, f'{ticket.bed.room.name} / {ticket.bed.label} marked resolved.')
    return redirect('core:maintenance')


@role_required()
def edit_property(request, pk):
    property_obj = get_object_or_404(scope_queryset(request, Property.objects.all(), field='pk'), pk=pk)
    form = PropertyForm(request.POST or None, instance=property_obj)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'properties.property_updated', obj=property_obj, property=property_obj)
        messages.success(request, f'{property_obj.name} updated.')
        return redirect('core:settings')
    return render(request, 'properties/property_form.html', {'form': form, 'title': f'Edit Property — {property_obj.name}'})
