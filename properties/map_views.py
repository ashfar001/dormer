import datetime
import json

from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from accounts.permissions import Role, is_admin_role, role_required
from audit.utils import log_action

from .availability import PURPOSE_BOOKING, PURPOSE_CHECKIN, bed_states, is_selectable
from .map_layout import LayoutError, build_layout, check_layout, floor_key, reset_beds
from .models import Bed, Floor, Room

MAP_ROLES = (Role.RECEPTIONIST,)
MAX_RANGE_DAYS = 366
# What reception can mark a bed as by hand; the rest follow from guests.
MARKS = [(status.value, status.label) for status in (
    Bed.Status.AVAILABLE, Bed.Status.CLEANING, Bed.Status.MAINTENANCE, Bed.Status.BLOCKED)]


def _rooms(property_obj):
    return Room.objects.filter(property=property_obj, is_active=True).select_related('floor').prefetch_related('beds')


def _parse_range(request):
    today = timezone.localdate()
    start = datetime.date.fromisoformat(request.GET.get('start') or today.isoformat())
    end = datetime.date.fromisoformat(request.GET.get('end') or (start + datetime.timedelta(days=1)).isoformat())
    if end <= start:
        raise ValueError('The end date must be after the start date.')
    if (end - start).days > MAX_RANGE_DAYS:
        raise ValueError('Choose a range of one year or less.')
    return start, end


def _related(queryset, property_obj, pk):
    """The booking/stay/check-in this map is for — only from this property."""
    if not pk:
        return None
    if not str(pk).isdigit():
        raise Http404
    return get_object_or_404(queryset, pk=pk, property=property_obj)


@role_required(*MAP_ROLES, require_property=True)
@require_GET
def map_data(request):
    from bookings.models import Booking
    from guests.models import GuestCheckinSession, GuestStay

    property_obj = request.active_property
    booking = _related(Booking.objects.select_related('guest'), property_obj, request.GET.get('booking'))
    stay = _related(GuestStay.objects.select_related('guest', 'booking'), property_obj, request.GET.get('stay'))
    session = _related(
        GuestCheckinSession.objects.select_related('guest', 'booking'), property_obj, request.GET.get('session'))
    purpose = request.GET.get('purpose') or PURPOSE_BOOKING
    if purpose not in (PURPOSE_BOOKING, PURPOSE_CHECKIN):
        return JsonResponse({'error': 'Unknown purpose.'}, status=400)
    try:
        start, end = _parse_range(request)
    except ValueError as exc:
        message = str(exc) if str(exc).endswith('.') else 'Enter valid dates.'
        return JsonResponse({'error': message}, status=400)

    guest = next((item.guest for item in (booking, stay, session) if item is not None and item.guest), None)
    gender = guest.gender if guest else request.GET.get('gender', '')
    if booking is None:
        booking = next((item.booking for item in (stay, session) if item is not None and item.booking), None)

    # A stay's own beds stay "occupied": this map is for moving to different ones.
    states = bed_states(property_obj, start, end, exclude_booking=booking)
    floors = floors_json(property_obj, states, purpose, gender)
    return JsonResponse({'start': start.isoformat(), 'end': end.isoformat(), 'floors': floors})


def floors_json(property_obj, states, purpose=PURPOSE_BOOKING, gender=''):
    """Every floor, room and bed the way room-map.js and room-scene.js draw them."""
    floors = []
    for floor in build_layout(_rooms(property_obj)):
        rooms = []
        for row in floor['rooms']:
            room = row['room']
            allowed = not gender or room.allows_guest_gender(gender)
            beds = [_bed_json(item, states[item['bed'].pk], purpose, allowed) for item in row['beds']]
            rooms.append({
                'id': room.pk, 'name': room.name, 'gender': room.dorm_gender,
                'gender_label': room.get_dorm_gender_display(), 'allowed': allowed, 'door': room.door_side,
                'x': row['x'], 'y': row['y'], 'w': row['w'], 'h': row['h'],
                'columns': row['columns'], 'rows': row['rows'],
                'free': sum(bed['selectable'] for bed in beds), 'total': len(beds), 'beds': beds,
            })
        floors.append({'id': floor['id'], 'name': floor['name'], 'rooms': rooms})
    return floors


def _bed_json(item, state, purpose, allowed):
    bed = item['bed']
    url = ''
    if state['stay_id']:
        url = reverse('reception:stay_detail', args=[state['stay_id']])
    elif state['booking_id']:
        url = reverse('bookings:assign_beds', args=[state['booking_id']])
    return {
        'id': bed.pk, 'label': bed.label, 'x': item['x'], 'y': item['y'], 'rotation': item['rotation'], 'tier': item['tier'],
        'state': state['state'], 'state_label': state['label'], 'guest': state['guest'],
        'start': state['start'].isoformat() if state['start'] else None,
        'until': state['until'].isoformat() if state['until'] else None,
        'url': url, 'lock_id': state['lock_id'], 'selectable': allowed and is_selectable(state, bed, purpose),
    }


@role_required(*MAP_ROLES, require_property=True)
@require_GET
def room_map(request):
    try:
        start, end = _parse_range(request)
    except ValueError:
        start = timezone.localdate()
        end = start + datetime.timedelta(days=1)
    return render(request, 'properties/room_map.html', {
        'start': start, 'end': end, 'marks': MARKS, 'can_edit_layout': is_admin_role(request.user),
        'has_rooms': _rooms(request.active_property).exists(),
        'needs_floors': _rooms(request.active_property).filter(floor=None).exists(),
    })


def _layout(property_obj):
    """Rooms, beds and floors for the editor."""
    return {
        'rooms': [
            {'id': row['room'].pk, 'name': row['room'].name, 'floor': floor['id'], 'door': row['room'].door_side,
             'gender': row['room'].dorm_gender, 'room_type': row['room'].room_type_id,
             'x': row['x'], 'y': row['y'], 'w': row['w'], 'h': max(row['h'], -(-row['rows'] // 2)),
             'beds': [{'id': item['bed'].pk, 'label': item['bed'].label, 'status': item['bed'].status,
                       'x': item['x'], 'y': item['y'], 'rotation': item['rotation'], 'tier': item['tier']}
                      for item in row['beds']]}
            for floor in build_layout(_rooms(property_obj)) for row in floor['rooms']
        ],
        'floors': [{'id': floor.pk, 'name': floor.name} for floor in sorted(property_obj.floors.all(), key=floor_key)],
    }


@role_required(require_property=True)
@require_GET
@ensure_csrf_cookie
def edit_map(request):
    property_obj = request.active_property
    return render(request, 'properties/room_map_edit.html', {
        **_layout(property_obj),
        'genders': Room.DormGender.choices, 'statuses': Bed.Status.choices,
        'room_types': property_obj.room_types.all(),
        'hidden_rooms': property_obj.rooms.filter(is_active=False),
    })


@role_required(require_property=True)
@require_GET
def layout_data(request):
    return JsonResponse(_layout(request.active_property))


@role_required(require_property=True)
@require_POST
def save_map(request):
    property_obj = request.active_property
    try:
        payload = json.loads(request.body)
        rows = payload['rooms']
    except (ValueError, TypeError, KeyError):
        return JsonResponse({'ok': False, 'error': 'The layout is not valid.'}, status=400)
    try:
        with transaction.atomic():
            rooms = {room.pk: room for room in Room.objects.select_for_update().filter(
                property=property_obj, is_active=True)}
            beds = {bed.pk: bed for bed in Bed.objects.filter(room__in=rooms)}
            floor_ids = set(property_obj.floors.values_list('pk', flat=True))
            cleaned = check_layout(rows, rooms, beds, floor_ids)
            if len(cleaned) != len(rooms):
                raise LayoutError('Rooms were added or removed. Reload and try again.')
            changed_beds = []
            for room, values, bed_rows in cleaned:
                for name, value in values.items():
                    setattr(room, name, value)
                for bed, bed_values in bed_rows:
                    for name, value in bed_values.items():
                        setattr(bed, name, value)
                    changed_beds.append(bed)
            # Position fields only, so a bed status changed meanwhile survives.
            Room.objects.bulk_update(rooms.values(), ['map_x', 'map_y', 'map_w', 'map_h', 'door_side', 'floor'])
            Bed.objects.bulk_update(changed_beds, ['map_x', 'map_y', 'rotation', 'tier'])
            log_action(request, 'room_map.updated', property=property_obj, metadata={'rooms': len(rooms)})
    except (LayoutError, TypeError) as exc:
        message = str(exc) if isinstance(exc, LayoutError) else 'The layout is not valid.'
        return JsonResponse({'ok': False, 'error': message}, status=400)
    return JsonResponse({'ok': True})


@role_required(require_property=True)
@require_POST
def reset_map(request):
    from django.contrib import messages

    property_obj = request.active_property
    with transaction.atomic():
        Room.objects.filter(property=property_obj).update(
            map_x=None, map_y=None, map_w=None, map_h=None, door_side=Room.DoorSide.BOTTOM)
        for room in Room.objects.filter(property=property_obj).prefetch_related('beds'):
            reset_beds(room)
        log_action(request, 'room_map.updated', property=property_obj, metadata={'reset': True})
    messages.success(request, 'The map is back to the automatic layout.')
    return redirect('properties:edit_map')


@role_required(require_property=True)
@require_POST
def add_floor(request):
    name = request.POST.get('name', '').strip()
    if not name or len(name) > 80:
        return JsonResponse({'ok': False, 'error': 'Enter a floor name of up to 80 characters.'}, status=400)
    property_obj = request.active_property
    if property_obj.floors.filter(name__iexact=name).exists():
        return JsonResponse({'ok': False, 'error': f'There is already a floor called {name}.'}, status=400)
    floor = Floor.objects.create(property=property_obj, name=name)
    log_action(request, 'room_map.floor_added', obj=floor, property=property_obj)
    return JsonResponse({'ok': True, 'id': floor.pk, 'name': floor.name})


@role_required(require_property=True)
@require_POST
def change_floor(request, pk):
    """Rename a floor, or delete it once it has no rooms."""
    property_obj = request.active_property
    floor = get_object_or_404(property_obj.floors, pk=pk)
    if request.POST.get('delete'):
        if floor.rooms.exists():
            return JsonResponse({'ok': False, 'error': f'{floor.name} still has rooms. Move them to another floor first.'}, status=400)
        log_action(request, 'room_map.floor_deleted', obj=floor, property=property_obj, metadata={'name': floor.name})
        floor.delete()
        return JsonResponse({'ok': True, 'message': f'{floor.name} deleted.'})
    name = request.POST.get('name', '').strip()
    if not name or len(name) > 80:
        return JsonResponse({'ok': False, 'error': 'Enter a floor name of up to 80 characters.'}, status=400)
    if property_obj.floors.exclude(pk=pk).filter(name__iexact=name).exists():
        return JsonResponse({'ok': False, 'error': f'There is already a floor called {name}.'}, status=400)
    floor.name = name
    floor.save(update_fields=['name'])
    log_action(request, 'room_map.floor_renamed', obj=floor, property=property_obj)
    return JsonResponse({'ok': True, 'message': f'Floor renamed to {name}.'})
