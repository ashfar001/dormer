from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset
from audit.utils import log_action

from .forms import BedForm, BedStatusForm, MaintenanceTicketForm, PropertyForm, RoomForm
from .models import Bed, MaintenanceTicket, Property, Room

# Matches core.views.MAINTENANCE_ROLES — the Maintenance page's "Create
# ticket" button is only shown to these roles, so the view it posts to must
# accept the same set.
MAINTENANCE_ROLES = (Role.RECEPTIONIST, Role.STAFF)


@role_required(Role.RECEPTIONIST)
def rooms_beds(request):
    rooms = scope_queryset(request, Room.objects.prefetch_related('beds').select_related('property', 'floor').annotate(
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
    return render(request, 'properties/rooms_beds.html', {
        'rooms': rooms,
        'total_beds': beds.count(),
        'available_beds': bed_counts.get(Bed.Status.AVAILABLE, 0),
        'occupied_beds': bed_counts.get(Bed.Status.OCCUPIED, 0),
        'cleaning_beds': bed_counts.get(Bed.Status.CLEANING, 0),
        'maintenance_beds': bed_counts.get(Bed.Status.MAINTENANCE, 0),
        'reserved_beds': bed_counts.get(Bed.Status.RESERVED, 0),
        'blocked_beds': bed_counts.get(Bed.Status.BLOCKED, 0),
        'bed_status_choices': Bed.Status.choices,
    })


@role_required(require_property=True)
def add_room(request):
    property_obj = request.active_property
    form = RoomForm(request.POST or None, property=property_obj)
    if request.method == 'POST' and form.is_valid():
        room = form.save()
        log_action(request, 'properties.room_created', obj=room, property=property_obj)
        messages.success(request, f'Room {room.name} added.')
        return redirect('properties:rooms_beds')
    return render(request, 'properties/room_form.html', {'form': form, 'title': 'Add Room'})


@role_required(require_property=True)
def edit_room(request, pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=pk)
    form = RoomForm(request.POST or None, property=room.property, instance=room)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'properties.room_updated', obj=room, property=room.property)
        messages.success(request, f'Room {room.name} updated.')
        return redirect('properties:rooms_beds')
    return render(request, 'properties/room_form.html', {'form': form, 'title': f'Edit Room — {room.name}'})


@role_required(require_property=True)
def add_bed(request, room_pk):
    room = get_object_or_404(scope_queryset(request, Room.objects.all()), pk=room_pk)
    form = BedForm(request.POST or None, room=room)
    if request.method == 'POST' and form.is_valid():
        bed = form.save()
        log_action(request, 'properties.bed_created', obj=bed, property=room.property)
        messages.success(request, f'Bed {bed.label} added to {room.name}.')
        return redirect('properties:rooms_beds')
    return render(request, 'properties/bed_form.html', {'form': form, 'room': room, 'title': f'Add Bed — {room.name}'})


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
        messages.success(request, f'{bed.room.name} / {bed.label} set to {bed.get_status_display()}.')
    return redirect('properties:rooms_beds')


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
