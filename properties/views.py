import datetime

from django.contrib import messages
from django.db import transaction
from django.db.models import ProtectedError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from audit.utils import log_action
from core.navigation import safe_path

from .availability import beds_with_guests, claimed_beds
from .forms import BedForm, BedStatusForm, MaintenanceTicketForm, PropertyForm, RoomForm
from .models import Bed, MaintenanceTicket, Property, Room, RoomType
from .stay_calendar import KIND_LABELS, build_calendar, client_items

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


def _answer(request, ok, text, **extra):
    """The Room Map's scripts get JSON; a plain form gets a message and the map."""
    if request.headers.get('X-Requested-With') == 'fetch':
        return JsonResponse({'ok': ok, 'message' if ok else 'error': text, **extra}, status=200 if ok else 400)
    (messages.success if ok else messages.error)(request, text)
    # Back to the page the button was on, if it said which one.
    return redirect(safe_path(request.POST.get('next')) or 'properties:room_map')


def _form_page(request, form, template, context):
    """Show the form again, or just its first error to a script."""
    if request.method == 'POST' and request.headers.get('X-Requested-With') == 'fetch':
        return _answer(request, False, next(iter(form.errors.values()))[0])
    return render(request, template, {'form': form, **context})


@role_required(Role.RECEPTIONIST)
def rooms_beds(request):
    # Kept for the many links and bookmarks to it: rooms and beds live on the map.
    return redirect('properties:room_map')


@role_required(Role.RECEPTIONIST)
def stay_calendar(request):
    """Every bed night by night: guests staying, booked and overdue, and the
    free nights reception can tap to start a booking. The same page shows the
    3D building for the chosen day. Rows and bars come from ``stay_calendar``.
    """
    from bookings.models import Booking

    today = timezone.localdate()
    try:
        start_date = datetime.date.fromisoformat(request.GET.get('start_date', ''))
        start_date + datetime.timedelta(days=366), start_date - datetime.timedelta(days=366)
    except (ValueError, OverflowError):
        start_date = today
    try:
        window_days = int(request.GET.get('days', STAY_CALENDAR_WINDOW_DAYS))
    except ValueError:
        window_days = STAY_CALENDAR_WINDOW_DAYS
    if window_days not in STAY_CALENDAR_WINDOW_CHOICES:
        window_days = STAY_CALENDAR_WINDOW_DAYS
    end_date = start_date + datetime.timedelta(days=window_days)

    room_type_id = request.GET.get('room_type', '')
    if not room_type_id.isdigit():
        room_type_id = ''
    rooms = scope_queryset(
        request, Room.objects.select_related('room_type', 'floor', 'property').prefetch_related('beds'),
    ).filter(is_active=True)
    if room_type_id:
        rooms = rooms.filter(room_type_id=room_type_id)
    rooms = list(rooms)
    floors, days, items = build_calendar(rooms, start_date, window_days, request.build_absolute_uri('/'))

    context = {
        'floors': floors,
        'days': days,
        'items': client_items(items),
        'needs_bed': scope_queryset(request, Booking.objects.select_related('guest')).filter(
            status=Booking.Status.RESERVED, beds=None, check_in_date__lt=end_date, checkout_date__gt=max(start_date, today),
        ).order_by('check_in_date'),
        # The 3D building shows one property at a time.
        'show_building': bool(rooms) and (request.active_property is not None or Property.objects.count() == 1),
        'start_date': start_date,
        'end_date': end_date - datetime.timedelta(days=1),
        'prev_start': start_date - datetime.timedelta(days=window_days),
        'next_start': start_date + datetime.timedelta(days=window_days),
        'today': today,
        'chosen_day': today if start_date <= today < end_date else start_date,
        'room_types': scope_queryset(request, RoomType.objects.all()),
        'room_type_id': room_type_id,
        'window_days': window_days,
        'lock_reasons': ['Repair', 'Cleaning', 'Group on hold', 'Owner use'],
        'window_choices': sorted(STAY_CALENDAR_WINDOW_CHOICES.items()),
        'kinds': [(kind, label) for kind, label in KIND_LABELS.items() if any(item['kind'] == kind for item in items)],
    }
    return render(request, 'properties/stay_calendar.html', context)


@role_required(require_property=True)
def add_room(request):
    property_obj = request.active_property
    form = RoomForm(request.POST or None, property=property_obj)
    if request.method == 'POST' and form.is_valid():
        room = form.save()
        log_action(request, 'properties.room_created', obj=room, property=property_obj)
        return _answer(request, True, f'Room {room.name} added.', id=room.pk)
    return _form_page(request, form, 'properties/room_form.html', {'title': 'Add Room'})


@role_required(require_property=True)
def edit_room(request, pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=pk)
    form = RoomForm(request.POST or None, property=room.property, instance=room)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'properties.room_updated', obj=room, property=room.property)
        return _answer(request, True, f'Room {room.name} updated.', id=room.pk)
    return _form_page(request, form, 'properties/room_form.html', {'title': f'Edit Room — {room.name}'})


@role_required(require_property=True)
def add_bed(request, room_pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=room_pk)
    form = BedForm(request.POST or None, room=room)
    if request.method == 'POST' and form.is_valid():
        bed = form.save()
        log_action(request, 'properties.bed_created', obj=bed, property=room.property)
        return _answer(request, True, f'Bed {bed.label} added to {room.name}.', id=bed.pk)
    return _form_page(request, form, 'properties/bed_form.html', {'room': room, 'title': f'Add Bed — {room.name}'})


@role_required(require_property=True)
def edit_bed(request, pk):
    bed = get_object_or_404(scope_queryset(request, Bed.objects.select_related('room'), field='room__property'), pk=pk)
    data = request.POST or None
    if data and 'status' not in data:  # the map renames without touching the status
        data = {**data.dict(), 'status': bed.status}
    form = BedForm(data, room=bed.room, instance=bed)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'properties.bed_updated', obj=bed, property=bed.room.property)
        return _answer(request, True, f'Bed {bed.label} updated.', id=bed.pk)
    return _form_page(request, form, 'properties/bed_form.html', {'room': bed.room, 'bed': bed, 'title': f'Edit Bed — {bed.room.name} / {bed.label}'})


@role_required(require_property=True)
@require_POST
def add_beds(request, room_pk):
    """The map's "Add beds" buttons: ``count`` beds, named by themselves."""
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=room_pk)
    try:
        count = int(request.POST.get('count', 1))
    except ValueError:
        count = 0
    if not 1 <= count <= 20 or room.beds.count() + count > 60:
        return _answer(request, False, 'Add 1 to 20 beds at a time, up to 60 in a room.')
    bunks = request.POST.get('style') == 'bunk'
    with transaction.atomic():
        beds = room.add_beds(count * 2 if bunks else count, bunks=bunks)
        log_action(request, 'properties.beds_added', obj=room, property=room.property,
                   metadata={'beds': [bed.label for bed in beds]})
    return _answer(request, True, f'{len(beds)} bed{"" if len(beds) == 1 else "s"} added to {room.name}.')


@role_required(require_property=True)
@require_POST
def delete_bed(request, pk):
    bed = get_object_or_404(scope_queryset(request, Bed.objects.select_related('room'), field='room__property'), pk=pk)
    room, label = bed.room, bed.label
    if bed.status in (Bed.Status.OCCUPIED, Bed.Status.RESERVED):
        return _answer(request, False, f'Cannot delete {room.name} / {label} — it is currently {bed.get_status_display().lower()}. Check the guest out first.')
    if claimed_beds([bed]):
        return _answer(request, False, f'Cannot delete {room.name} / {label} — it has a guest, booking or lock. Move that first.')
    try:
        bed.delete()
    except ProtectedError:
        return _answer(request, False, f'Cannot delete {room.name} / {label} — it has past stay history on record.')
    log_action(request, 'properties.bed_deleted', property=room.property, metadata={'room': room.name, 'label': label})
    return _answer(request, True, f'Bed {room.name} / {label} deleted.')


@role_required(require_property=True)
@require_POST
def delete_room(request, pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=pk)
    name, property_obj = room.name, room.property
    if room.beds.filter(status__in=[Bed.Status.OCCUPIED, Bed.Status.RESERVED]).exists():
        return _answer(request, False, f'Cannot delete {name} — it has an occupied or reserved bed. Check the guest out first.')
    if claimed_beds(room.beds.all()):
        return _answer(request, False, f'Cannot delete {name} — one of its beds has a guest, booking or lock. Move that first.')
    try:
        room.delete()
    except ProtectedError:
        return _answer(request, False, f'Cannot delete {name} — one of its beds has past stay history on record.')
    log_action(request, 'properties.room_deleted', property=property_obj, metadata={'room': name})
    return _answer(request, True, f'Room {name} deleted.')


@role_required(Role.RECEPTIONIST)
@require_POST
def set_bed_status(request, pk):
    bed = get_object_or_404(scope_queryset(request, Bed.objects.select_related('room'), field='room__property'), pk=pk)
    form = BedStatusForm(request.POST)
    if not form.is_valid():
        return _answer(request, False, 'Could not update that bed. Please try again.')
    name = f'{bed.room.name} / {bed.label}'
    if beds_with_guests([bed]):
        return _answer(request, False, f'{name} has a guest in it. Check the guest out first.')
    bed.status = form.cleaned_data['status']
    if bed.status != Bed.Status.RESERVED:
        bed.reserved_by_session = None
        bed.locked_until = None
    bed.save(update_fields=['status', 'reserved_by_session', 'locked_until'])
    log_action(request, 'properties.bed_status_changed', obj=bed, property=bed.room.property, metadata={'status': bed.status})
    return _answer(request, True, f'{name} set to {bed.get_status_display()}.')


@role_required(Role.RECEPTIONIST)
@require_POST
def bulk_set_bed_status(request):
    bed_ids = [pk for pk in request.POST.getlist('bed_ids') if pk.isdigit()]
    status = request.POST.get('status')
    if status not in Bed.Status.values:
        return _answer(request, False, 'Invalid status.')
    selected = scope_queryset(request, Bed.objects.select_related('room'), field='room__property').filter(pk__in=bed_ids)
    if not selected:
        return _answer(request, False, 'Select at least one bed first.')

    # Only checkout frees a bed with a guest in it. Those are skipped, so one
    # occupied bed in the selection doesn't stop the rest.
    staying = beds_with_guests(selected)
    occupied = [bed for bed in selected if bed.status == Bed.Status.OCCUPIED or bed.pk in staying]
    beds = [bed for bed in selected if bed not in occupied]
    if beds:
        extra = {} if status == Bed.Status.RESERVED else {'reserved_by_session': None, 'locked_until': None}
        Bed.objects.filter(pk__in=[bed.pk for bed in beds]).update(status=status, **extra)
        log_action(request, 'properties.bed_status_bulk_changed', property=request.active_property, metadata={
            'beds': [f'{bed.room.name} / {bed.label}' for bed in beds], 'status': status,
        })

    count = len(beds)
    parts = [f'{count} bed{"" if count == 1 else "s"} set to {Bed.Status(status).label}.'] if count else []
    if occupied:
        names = ', '.join(f'{bed.room.name} / {bed.label}' for bed in occupied)
        parts.append(f'{len(occupied)} occupied bed{"" if len(occupied) == 1 else "s"} skipped ({names}) — check the guest out first.')
    return _answer(request, bool(count), ' '.join(parts))


@role_required(*MAINTENANCE_ROLES, require_property=True)
def create_maintenance_ticket(request):
    property_obj = request.active_property
    bed_queryset = scope_queryset(
        request, Bed.objects.select_related('room').exclude(status=Bed.Status.MAINTENANCE).exclude(
            pk__in=MaintenanceTicket.objects.filter(status=MaintenanceTicket.Status.OPEN).values('bed')), field='room__property'
    )
    form = MaintenanceTicketForm(request.POST or None, bed_queryset=bed_queryset)
    if request.method == 'POST' and form.is_valid():
        ticket = form.save(commit=False)
        ticket.created_by = request.user
        ticket.save()
        bed = ticket.bed
        # With a guest in it, the bed stays theirs and only the ticket is logged.
        if not beds_with_guests([bed]):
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
    old_upi_id = property_obj.upi_id
    form = PropertyForm(request.POST or None, instance=property_obj)
    if request.method == 'POST' and form.is_valid():
        form.save()
        # Guests' money goes to the UPI ID, so a change of it is always traceable.
        moved = {'upi_id': {'from': old_upi_id, 'to': property_obj.upi_id}} if property_obj.upi_id != old_upi_id else {}
        log_action(request, 'properties.property_updated', obj=property_obj, property=property_obj, metadata=moved)
        messages.success(request, f'{property_obj.name} updated.')
        return redirect('core:settings')
    return render(request, 'properties/property_form.html', {'form': form, 'title': f'Edit Property — {property_obj.name}'})
