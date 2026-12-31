"""Where rooms and beds sit on the floor map.

Admins can arrange everything in the layout editor; anything they haven't
placed is laid out here at read time and never saved. Two grids are used: the
floor grid (24 cells wide) holds rooms, and each floor cell is 2×2 room-grid
cells, which hold beds. A bed covers 2×4 room-grid cells.
"""

import re

from .models import Bed

FLOOR_COLUMNS = 24
MAX_ROWS = 200
BED_W, BED_L = 2, 4
BED_PITCH = 3           # bed width plus a gap
ROW_PITCH = 6           # bed length plus an aisle
MIN_ROOM_W, AUTO_ROOM_H = 4, 5
MAX_AUTO_PER_ROW = FLOOR_COLUMNS * 2 // BED_PITCH
FLOOR_WORDS = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth']


def natural_key(label):
    return [(0, int(part), '') if part.isdigit() else (1, 0, part.lower()) for part in re.split(r'(\d+)', label) if part]


def bed_size(rotation):
    return (BED_L, BED_W) if rotation == 90 else (BED_W, BED_L)


def overlaps(a, b):
    """Whether two ``(x, y, w, h)`` rectangles share any area."""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def _auto_room_size(bed_count):
    per_row = min(max((bed_count + 1) // 2, 1), MAX_AUTO_PER_ROW)
    rows = max(2, -(-bed_count // per_row))
    return max(MIN_ROOM_W, -(-per_row * BED_PITCH // 2)), max(AUTO_ROOM_H, -(-(rows * ROW_PITCH - 2) // 2))


def floor_level(name):
    """How high a floor stands, judged from its name, so "Ground floor" sits
    under "First floor" however they were added."""
    words = re.findall(r'[a-z]+|\d+', name.lower())
    if any(word in ('basement', 'cellar', 'underground') for word in words):
        return -1
    if any(word in ('ground', 'g', 'gf') for word in words):
        return 0
    for word in words:
        if word.isdigit():
            return int(word)
        if word in FLOOR_WORDS:
            return FLOOR_WORDS.index(word) + 1
    return 90 if any(word in ('roof', 'rooftop', 'terrace', 'top') for word in words) else 80


def floor_key(floor):
    return floor.sort_order, floor_level(floor.name), natural_key(floor.name)


def pair_beds(beds):
    """Beds as they stand: ``[(bed, upper bunk or None)]`` in label order.

    Bunks that were arranged share a position. Others go by label: an upper
    belongs to the nearest lower before it (A1 lower, A2 upper). A bunk whose
    partner was deleted comes back as a single bed.
    """
    beds = sorted(beds, key=lambda bed: (natural_key(bed.label), bed.pk))
    uppers, waiting = {}, []
    lowers = {(bed.map_x, bed.map_y): bed for bed in beds if bed.tier == Bed.Tier.LOWER and bed.map_x is not None}
    for bed in beds:
        lower = lowers.get((bed.map_x, bed.map_y)) if bed.tier == Bed.Tier.UPPER else None
        if lower and lower.pk not in uppers:
            uppers[lower.pk] = bed
    paired = {bed.pk for bed in uppers.values()}
    for bed in beds:
        if bed.tier == Bed.Tier.LOWER and bed.pk not in uppers:
            waiting.append(bed)
        elif bed.tier == Bed.Tier.UPPER and bed.pk not in paired and waiting:
            uppers[waiting.pop().pk] = bed
            paired.add(bed.pk)
    return [(bed, uppers.get(bed.pk)) for bed in beds if bed.pk not in paired]


def set_bed_style(room, bunks):
    """Make a room's beds double-deckers (two by two, in label order) or all
    single. Beds that already are double-deckers keep their partner."""
    pairs = pair_beds(room.beds.all())
    changed = []
    if bunks:
        singles = [bed for bed, upper in pairs if upper is None]
        pairs = [pair for pair in pairs if pair[1] is not None]
        pairs += [(singles[i], singles[i + 1] if i + 1 < len(singles) else None) for i in range(0, len(singles), 2)]
    for bed, upper in pairs:
        if bunks and upper is not None:
            bed.tier, upper.tier = Bed.Tier.LOWER, Bed.Tier.UPPER
            upper.map_x, upper.map_y, upper.rotation = bed.map_x, bed.map_y, bed.rotation
        else:
            bed.tier = Bed.Tier.SINGLE
            if upper is not None:  # needs its own place on the floor now
                upper.tier, upper.map_x, upper.map_y = Bed.Tier.SINGLE, None, None
        changed += [bed] + ([upper] if upper is not None else [])
    Bed.objects.bulk_update(changed, ['tier', 'map_x', 'map_y', 'rotation'])


def reset_beds(room):
    """Automatic positions for one room; double-deckers keep their partner,
    which is why their positions are written down rather than left empty."""
    beds = list(room.beds.all())
    pairs = pair_beds(beds)
    for bed in beds:
        bed.map_x = bed.map_y = None
        bed.rotation = 0
        bed.tier = Bed.Tier.SINGLE
    if any(upper for _bed, upper in pairs):
        columns = _auto_room_size(len(pairs))[0] * 2
        slots = ((x, y) for y in range(0, MAX_ROWS * 2, ROW_PITCH) for x in range(0, columns - BED_W + 1, BED_PITCH))
        for bed, upper in pairs:
            bed.map_x, bed.map_y = next(slots)
            if upper:
                bed.tier, upper.tier = Bed.Tier.LOWER, Bed.Tier.UPPER
                upper.map_x, upper.map_y = bed.map_x, bed.map_y
    Bed.objects.bulk_update(beds, ['map_x', 'map_y', 'rotation', 'tier'])


def layout_beds(beds, columns, rows):
    """``([{bed, x, y, rotation, tier}], columns, rows)`` in label order, with
    the room-grid size needed to show them."""
    pairs = pair_beds(beds)
    placed = {
        bed.pk: (bed.map_x, bed.map_y, *bed_size(bed.rotation))
        for bed, _upper in pairs if bed.map_x is not None and bed.map_y is not None
    }
    turned = {bed.pk: bed.rotation if bed.pk in placed else 0 for bed, _upper in pairs}
    slots = (
        (x, y, BED_W, BED_L)
        for y in range(0, MAX_ROWS * 2, ROW_PITCH) for x in range(0, max(columns - BED_W + 1, 1), BED_PITCH)
    )
    for bed, _upper in pairs:
        if bed.pk not in placed:
            placed[bed.pk] = next(slot for slot in slots if not any(overlaps(slot, other) for other in placed.values()))
    columns = max([columns, *(x + w for x, _y, w, _h in placed.values())])
    rows = max([rows, *(y + h for _x, y, _w, h in placed.values())])
    result = []
    for bed, upper in pairs:
        spot = {'x': placed[bed.pk][0], 'y': placed[bed.pk][1], 'rotation': turned[bed.pk]}
        result.append({'bed': bed, 'tier': Bed.Tier.LOWER if upper else Bed.Tier.SINGLE, **spot})
        if upper:
            result.append({'bed': upper, 'tier': Bed.Tier.UPPER, **spot})
    result.sort(key=lambda item: (natural_key(item['bed'].label), item['bed'].pk))
    return result, columns, rows


def layout_rooms(rooms):
    """``{room_id: (x, y, w, h)}`` for the rooms of one floor."""
    placed, waiting = {}, []
    for room in sorted(rooms, key=lambda room: natural_key(room.name)):
        if None in (room.map_x, room.map_y, room.map_w, room.map_h):
            waiting.append(room)
        else:
            placed[room.pk] = (room.map_x, room.map_y, room.map_w, room.map_h)
    x, y = 0, max([0, *(py + ph for _px, py, _pw, ph in placed.values())])
    row_height = 0
    for room in waiting:
        w, h = _auto_room_size(len(pair_beds(room.beds.all())))
        w, h = min(room.map_w or w, FLOOR_COLUMNS), room.map_h or h
        if x + w > FLOOR_COLUMNS:
            x, y, row_height = 0, y + row_height, 0
        placed[room.pk] = (x, y, w, h)
        x, row_height = x + w, max(row_height, h)
    return placed


def build_layout(rooms):
    """Floors → rooms → beds with positions, for the data endpoint."""
    floors = {}
    for room in rooms:
        floors.setdefault(room.floor, []).append(room)
    result = []
    for floor in sorted(floors, key=lambda f: (f is None, floor_key(f) if f else ())):
        positions = layout_rooms(floors[floor])
        room_rows = []
        for room in sorted(floors[floor], key=lambda room: natural_key(room.name)):
            x, y, w, h = positions[room.pk]
            beds, columns, rows = layout_beds(room.beds.all(), w * 2, h * 2)
            room_rows.append({
                'room': room, 'x': x, 'y': y, 'w': w, 'h': h, 'columns': columns, 'rows': rows,
                'beds': beds,
            })
        result.append({'id': floor.pk if floor else None, 'name': floor.name if floor else 'No floor set',
                       'rooms': room_rows})
    return result


class LayoutError(ValueError):
    pass


def _whole(value, low, high, what):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise LayoutError(f'{what} is out of bounds.')
    return value


def check_layout(rooms, room_objects, bed_objects, floor_ids):
    """Validate a posted layout. Returns ``[(room, values, [(bed, values)])]``.

    ``room_objects``/``bed_objects`` are the property's own, by id: anything
    else in the payload is refused.
    """
    if not isinstance(rooms, list):
        raise LayoutError('The layout is not valid.')
    cleaned, by_floor, seen_rooms = [], {}, set()
    for row in rooms:
        if not isinstance(row, dict) or not isinstance(row.get('beds'), list):
            raise LayoutError('The layout is not valid.')
        room = room_objects.get(row.get('id'))
        if room is None or room.pk in seen_rooms:
            raise LayoutError('A room in the layout was not found. Reload and try again.')
        seen_rooms.add(room.pk)
        floor_id = row.get('floor')
        if floor_id is not None and floor_id not in floor_ids:
            raise LayoutError('A floor in the layout was not found. Reload and try again.')
        w = _whole(row.get('w'), 2, FLOOR_COLUMNS, f'{room.name} width')
        h = _whole(row.get('h'), 2, 60, f'{room.name} height')
        x = _whole(row.get('x'), 0, FLOOR_COLUMNS - w, f'{room.name}')
        y = _whole(row.get('y'), 0, MAX_ROWS, f'{room.name}')
        if row.get('door') not in room.DoorSide.values:
            raise LayoutError(f'{room.name} has an unknown door side.')
        for other, box in by_floor.setdefault(floor_id, []):
            if overlaps((x, y, w, h), box):
                raise LayoutError(f'{room.name} overlaps {other}. Move one of them.')
        by_floor[floor_id].append((room.name, (x, y, w, h)))
        beds = _check_beds(room, row['beds'], w * 2, h * 2, bed_objects)
        cleaned.append((room, {'map_x': x, 'map_y': y, 'map_w': w, 'map_h': h, 'door_side': row['door'],
                               'floor_id': floor_id}, beds))
    return cleaned


def _check_beds(room, rows, columns, lines, bed_objects):
    cleaned, boxes = [], []
    expected = {bed_id for bed_id, bed in bed_objects.items() if bed.room_id == room.pk}
    for row in rows:
        bed = bed_objects.get(row.get('id')) if isinstance(row, dict) else None
        if bed is None or bed.pk not in expected:
            raise LayoutError('A bed in the layout was not found. Reload and try again.')
        expected.discard(bed.pk)
        name = f'{room.name} / {bed.label}'
        rotation, tier = row.get('rotation'), row.get('tier')
        if rotation not in (0, 90) or tier not in Bed.Tier.values:
            raise LayoutError(f'{name} is not valid.')
        w, h = bed_size(rotation)
        x = _whole(row.get('x'), 0, columns - w, f'{name}')
        y = _whole(row.get('y'), 0, lines - h, f'{name}')
        for other, box, other_tier in boxes:
            stacked = box == (x, y, w, h) and {tier, other_tier} == {Bed.Tier.LOWER.value, Bed.Tier.UPPER.value}
            if overlaps((x, y, w, h), box) and not stacked:
                raise LayoutError(f'{name} overlaps {other}. Move one of them.')
        boxes.append((name, (x, y, w, h), tier))
        cleaned.append((bed, {'map_x': x, 'map_y': y, 'rotation': rotation, 'tier': tier}))
    if expected:
        raise LayoutError(f'{room.name} has beds missing from the layout. Reload and try again.')
    for name, box, tier in boxes:
        if tier == Bed.Tier.UPPER and not any(b == box and t == Bed.Tier.LOWER for _n, b, t in boxes):
            raise LayoutError(f'{name} is an upper bunk with no lower bunk beneath it.')
    return cleaned
