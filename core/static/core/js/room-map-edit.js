// Room Map editor: floors, rooms and beds in one place.
// Positions save by themselves a moment after each change; overlaps are shown
// in red here and refused by properties/map_layout.py. Adding, renaming and
// deleting go to the server at once and the layout is read again.
(function () {
  'use strict';
  const root = document.getElementById('mapEditor');
  if (!root) return;
  const $ = function (id) { return document.getElementById(id); };
  let rooms = JSON.parse($('meRooms').textContent);
  let floors = JSON.parse($('meFloors').textContent);
  const COLUMNS = 24;
  const THREE_URL = document.currentScript.dataset.three;
  let scene = null;
  let floorId = rooms.length ? rooms[0].floor : floors.length ? floors[0].id : null;
  let room = null;
  let bed = null; // in a double-decker: the lower one
  let part = null; // the bed whose name and status are shown
  let dirty = false;
  let timer = null;
  let saving = null;

  function size(item) { return item.rotation === 90 ? [4, 2] : [2, 4]; }
  function rect(item) { return item.beds ? [item.x, item.y, item.w, item.h] : [item.x, item.y].concat(size(item)); }
  function hit(a, b) { return a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3]; }
  function upperOf(lower) { return room.beds.find(function (b) { return b.tier === 'upper' && b.x === lower.x && b.y === lower.y; }); }
  function onFloor() { return rooms.filter(function (r) { return r.floor === floorId; }); }
  function clamp(value, low, high) { return Math.max(low, Math.min(high, value)); }
  function say(text, tone) { $('meStatus').textContent = text; $('meStatus').className = 'me-status' + (tone ? ' is-' + tone : ''); }
  function overlapping() {
    return rooms.some(badRoom) || rooms.some(function (r) { return r.beds.some(function (b) { return b.tier !== 'upper' && badBed(b, r); }); });
  }
  function touched() {
    dirty = true;
    say('');
    clearTimeout(timer);
    timer = setTimeout(save, 700);
  }

  // Resolves to true once everything on screen is stored.
  function save() {
    clearTimeout(timer);
    if (saving) return saving.then(function () { return dirty ? save() : true; });
    if (!dirty) return Promise.resolve(true);
    if (overlapping()) {
      say('The red ones overlap. Move them apart to save.', 'bad');
      return Promise.resolve(false);
    }
    dirty = false;
    say('Saving…');
    saving = post(root.dataset.save, JSON.stringify({ rooms: rooms }), { 'Content-Type': 'application/json' }).then(function (data) {
      say(data.ok ? 'Saved' : data.error, data.ok ? 'good' : 'bad');
      return data.ok;
    }, function () {
      dirty = true;
      say('Not saved. Check your connection.', 'bad');
      return false;
    }).then(function (ok) { saving = null; return ok; });
    return saving;
  }

  // Send one change (add, rename, delete …), then show the stored result.
  function act(url, data, id) {
    return save().then(function (ok) {
      if (!ok) throw new Error('Move the red ones apart first.');
      return post(id ? url.replace('/0/', '/' + id + '/') : url, new URLSearchParams(data));
    }).then(function (answer) {
      if (!answer.ok) throw new Error(answer.error);
      return fetch(root.dataset.layout).then(function (response) { return response.json(); }).then(function (layout) {
        const keep = { room: answer.id && url === root.dataset.roomAdd ? answer.id : room && room.id, bed: bed && bed.id, part: part && part.id };
        rooms = layout.rooms;
        floors = layout.floors;
        room = rooms.find(function (r) { return r.id === keep.room; }) || null;
        bed = room && room.beds.find(function (b) { return b.id === keep.bed && b.tier !== 'upper'; }) || null;
        part = bed && room.beds.find(function (b) { return b.id === keep.part && (b === bed || b === upperOf(bed)); }) || bed;
        if (room) { floorId = room.floor; makeSpace(room); }
        say(answer.message || 'Saved', 'good');
        render();
        return answer;
      });
    });
  }
  function complain(error) {
    say(error instanceof TypeError || error instanceof SyntaxError ? 'That did not work. Check your connection and try again.' : error.message, 'bad');
    render(); // put back what the fields showed before
  }

  // A room that grew pushes the rooms below it down.
  function makeSpace(grown) {
    let moved = false;
    const queue = [grown];
    while (queue.length) {
      const pusher = queue.shift();
      rooms.forEach(function (other) {
        if (other === pusher || other === grown || other.floor !== pusher.floor || !hit(rect(pusher), rect(other))) return;
        other.y = pusher.y + pusher.h;
        queue.push(other);
        moved = true;
      });
    }
    if (moved) touched();
  }

  function badBed(item, inRoom) {
    const box = rect(item);
    if (box[0] + box[2] > inRoom.w * 2 || box[1] + box[3] > inRoom.h * 2) return true;
    return inRoom.beds.some(function (other) {
      if (other === item || other.tier === 'upper') return false;
      return hit(box, rect(other));
    });
  }
  function badRoom(item) {
    return rooms.some(function (other) { return other !== item && other.floor === item.floor && hit(rect(item), rect(other)); });
  }

  function makeItem(grid, item, label, note, handlers) {
    const box = rect(item);
    const node = document.createElement('button');
    node.type = 'button';
    node.className = 'me-item' + (handlers.active ? ' is-active' : '') + (handlers.bad ? ' is-bad' : '') + (item.door ? ' door-' + item.door : '');
    ['x', 'y', 'w', 'h'].forEach(function (name, index) { node.style.setProperty('--' + name, box[index]); });
    node.append(label);
    const small = document.createElement('small');
    small.textContent = note + (handlers.bad ? ' · overlaps' : '');
    node.appendChild(small);
    node.dataset.key = (item.beds ? 'r' : 'b') + item.id;

    node.addEventListener('pointerdown', function (event) {
      if (event.button) return;
      const cell = parseFloat(getComputedStyle(grid).getPropertyValue('--cell'));
      const startX = event.clientX;
      const startY = event.clientY;
      const fromX = item.x;
      const fromY = item.y;
      let moved = false;
      node.setPointerCapture(event.pointerId);
      node.classList.add('is-dragging');
      function move(e) {
        const x = clamp(fromX + Math.round((e.clientX - startX) / cell), 0, handlers.maxX);
        const y = clamp(fromY + Math.round((e.clientY - startY) / cell), 0, handlers.maxY);
        if (x === item.x && y === item.y) return;
        moved = true;
        handlers.move(x, y);
        node.style.setProperty('--x', x);
        node.style.setProperty('--y', y);
      }
      function done() {
        node.removeEventListener('pointermove', move);
        node.removeEventListener('pointerup', done);
        node.removeEventListener('pointercancel', done);
        if (moved) touched();
        handlers.select(moved);
      }
      node.addEventListener('pointermove', move);
      node.addEventListener('pointerup', done);
      node.addEventListener('pointercancel', done);
    });
    node.addEventListener('click', function (event) { if (event.detail === 0) handlers.select(); }); // keyboard
    node.addEventListener('keydown', function (event) {
      const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
      if (!step) return;
      event.preventDefault();
      handlers.move(clamp(item.x + step[0], 0, handlers.maxX), clamp(item.y + step[1], 0, handlers.maxY));
      touched();
      handlers.select(true);
    });
    grid.appendChild(node);
  }

  function addFloorButton() {
    const add = document.createElement('button');
    add.type = 'button';
    add.className = 'me-tab-add';
    add.textContent = '+ Add floor';
    add.addEventListener('click', function () {
      ask('Add floor', 'Add floor', '', function (form) {
        return act(root.dataset.floorAdd, { name: form.name.value }).then(function (data) {
          floorId = data.id;
          room = bed = part = null;
          say(data.name + ' added. Now add rooms to it, or bring them from another floor.', 'good');
          render();
        });
      });
    });
    return add;
  }

  function render() {
    const focused = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.key : null;
    const known = floors.slice();
    if (!floors.length || rooms.some(function (r) { return r.floor === null; })) known.push({ id: null, name: 'No floor set' });
    if (!known.some(function (f) { return f.id === floorId; })) floorId = known[0].id;
    $('meTabs').replaceChildren.apply($('meTabs'), known.map(function (floor) {
      const tab = document.createElement('button');
      tab.type = 'button';
      tab.textContent = floor.name;
      tab.setAttribute('aria-pressed', String(floor.id === floorId));
      tab.addEventListener('click', function () { floorId = floor.id; room = bed = part = null; render(); });
      return tab;
    }).concat(addFloorButton()));
    $('meFloorRename').hidden = $('meFloorDelete').hidden = floorId === null;
    $('meEmpty').hidden = onFloor().length > 0;

    const plan = $('mePlan');
    plan.replaceChildren();
    plan.style.setProperty('--cols', COLUMNS);
    plan.style.setProperty('--rows', Math.max.apply(null, [8].concat(onFloor().map(function (r) { return r.y + r.h + 3; }))));
    onFloor().forEach(function (item) {
      makeItem(plan, item, item.name, item.beds.length + (item.beds.length === 1 ? ' bed' : ' beds'), {
        active: item === room, bad: badRoom(item), maxX: COLUMNS - item.w, maxY: 200,
        move: function (x, y) { item.x = x; item.y = y; },
        select: function (moved) {
          if (room !== item) bed = part = null;
          room = item;
          render();
          if (!moved) $('meRoom').scrollIntoView({ block: 'start', behavior: 'smooth' });
        },
      });
    });

    const elsewhere = rooms.filter(function (r) { return r.floor !== floorId; });
    $('meBringBox').hidden = !elsewhere.length;
    $('meBring').replaceChildren.apply($('meBring'), [new Option('Bring a room to this floor…', '')].concat(elsewhere.map(function (r) {
      return new Option(r.name + ' (' + known.concat([{ id: null, name: 'No floor set' }]).find(function (f) { return f.id === r.floor; }).name + ')', r.id);
    })));

    $('meRoom').hidden = !room;
    if (room) renderRoom(known);
    preview();
    if (focused) {
      const again = root.querySelector('[data-key="' + focused + '"]');
      if (again) again.focus({ preventScroll: true });
    }
  }

  function preview() {
    $('mePreview').hidden = !(scene && room);
    if (!scene || !room) return;
    const view = Object.assign({}, room, {
      columns: room.w * 2, rows: room.h * 2, free: undefined, allowed: true,
      beds: room.beds.map(function (item) { return Object.assign({ selectable: true, state: { cleaning: 'cleaning', maintenance: 'maintenance', blocked: 'blocked' }[item.status] || 'free' }, item); }),
    });
    scene.update({ floors: [{ id: 0, name: '', rooms: [view] }], floor: 0, room: room.id, selected: part && bed ? [part.id] : [] });
  }

  function moveToFloor(item, target) {
    item.floor = target;
    if (!badRoom(item)) return;
    // Beside the other rooms if there is space, otherwise below them.
    const others = rooms.filter(function (r) { return r !== item && r.floor === target; });
    item.x = Math.max.apply(null, others.map(function (r) { return r.x + r.w; }));
    item.y = 0;
    if (item.x + item.w <= COLUMNS) return;
    item.x = 0;
    item.y = Math.max.apply(null, others.map(function (r) { return r.y + r.h; }));
  }

  function renderRoom(known) {
    $('meRoomName').textContent = room.name;
    $('meName').value = room.name;
    $('meGender').value = room.gender;
    if ($('meType')) $('meType').value = room.room_type || '';
    $('meFloor').replaceChildren.apply($('meFloor'), known.concat(known.some(function (f) { return f.id === null; }) ? [] : [{ id: null, name: 'No floor set' }]).map(function (floor) {
      return new Option(floor.name, floor.id === null ? '' : floor.id, false, floor.id === room.floor);
    }));
    $('meWidth').value = room.w;
    $('meHeight').value = room.h;
    $('meDoor').value = room.door;

    const grid = $('meBeds');
    grid.replaceChildren();
    grid.style.setProperty('--cols', room.w * 2);
    grid.style.setProperty('--rows', room.h * 2);
    room.beds.forEach(function (item) {
      if (item.tier === 'upper') return;
      const above = item.tier === 'lower' ? upperOf(item) : null;
      const box = size(item);
      makeItem(grid, item, item.label, above ? '+ ' + above.label + ' above' : '', {
        active: item === bed, bad: badBed(item, room), maxX: Math.max(room.w * 2 - box[0], 0), maxY: Math.max(room.h * 2 - box[1], 0),
        move: function (x, y) { if (above) { above.x = x; above.y = y; } item.x = x; item.y = y; },
        select: function () { if (bed !== item) part = item; bed = item; render(); },
      });
    });

    $('meBed').hidden = !bed;
    $('meTip').hidden = Boolean(bed);
    if (!bed) return;
    if (!part) part = bed;
    const above = bed.tier === 'lower' ? upperOf(bed) : null;
    $('meParts').hidden = !above;
    $('meParts').replaceChildren.apply($('meParts'), above ? [[bed, 'Lower: '], [above, 'Upper: ']].map(function (item) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = item[1] + item[0].label;
      button.setAttribute('aria-pressed', String(part === item[0]));
      button.addEventListener('click', function () { part = item[0]; render(); });
      return button;
    }) : []);
    $('meBedName').value = part.label;
    $('meBedStatus').value = part.status;
    const options = [new Option('None', '')];
    room.beds.forEach(function (item) {
      if (item !== bed && (item.tier === 'single' || item === above)) options.push(new Option(item.label, item.id, false, item === above));
    });
    $('meStack').replaceChildren.apply($('meStack'), options);
  }

  function freeSpot(item) {
    const box = size(item);
    for (let y = 0; y + box[1] <= room.h * 2; y += 1) {
      for (let x = 0; x + box[0] <= room.w * 2; x += 1) {
        const free = !room.beds.some(function (other) { return other !== item && other.tier !== 'upper' && hit([x, y].concat(box), rect(other)); });
        if (free) return [x, y];
      }
    }
    return null;
  }

  function stack(lower, upper) {
    lower.tier = 'lower';
    upper.tier = 'upper';
    upper.x = lower.x;
    upper.y = lower.y;
    upper.rotation = lower.rotation;
  }

  function unstack(lower) {
    const upper = lower.tier === 'lower' ? upperOf(lower) : null;
    lower.tier = 'single';
    if (!upper) return true;
    upper.tier = 'single';
    const spot = freeSpot(upper);
    if (spot) { upper.x = spot[0]; upper.y = spot[1]; return true; }
    // Full room: make it longer rather than leave two beds on one spot.
    upper.rotation = 0;
    upper.x = 0;
    upper.y = room.h * 2;
    room.h += 2;
    makeSpace(room);
    return false;
  }

  function roomControl(id, apply) {
    $(id).addEventListener('change', function (event) { apply(event.target.value); touched(); render(); });
  }
  roomControl('meWidth', function (value) { room.w = clamp(parseInt(value, 10) || room.w, 2, COLUMNS); room.x = Math.min(room.x, COLUMNS - room.w); });
  roomControl('meHeight', function (value) { room.h = clamp(parseInt(value, 10) || room.h, 2, 60); makeSpace(room); });
  roomControl('meDoor', function (value) { room.door = value; });
  roomControl('meFloor', function (value) {
    floorId = value === '' ? null : Number(value);
    moveToFloor(room, floorId);
  });
  roomControl('meStack', function (value) {
    unstack(bed);
    if (value) stack(bed, room.beds.find(function (item) { return item.id === Number(value); }));
  });
  $('meRotate').addEventListener('click', function () {
    const above = bed.tier === 'lower' ? upperOf(bed) : null;
    [bed, above].filter(Boolean).forEach(function (item) {
      item.rotation = item.rotation === 90 ? 0 : 90;
      item.x = clamp(item.x, 0, Math.max(room.w * 2 - size(item)[0], 0));
      item.y = clamp(item.y, 0, Math.max(room.h * 2 - size(item)[1], 0));
    });
    touched();
    render();
  });
  $('meBunkAll').addEventListener('click', function () {
    const singles = room.beds.filter(function (item) { return item.tier === 'single'; });
    for (let i = 0; i + 1 < singles.length; i += 2) stack(singles[i], singles[i + 1]);
    bed = part = null;
    touched();
    render();
  });
  $('meUnbunkAll').addEventListener('click', function () {
    room.beds.filter(function (item) { return item.tier === 'lower'; }).forEach(unstack);
    bed = part = null;
    touched();
    render();
  });

  $('meBring').addEventListener('change', function (event) {
    const item = rooms.find(function (r) { return r.id === Number(event.target.value); });
    if (!item) return;
    moveToFloor(item, floorId);
    room = item;
    bed = part = null;
    touched();
    render();
  });

  function post(url, body, headers) {
    return fetch(url, { method: 'POST', headers: Object.assign({ 'X-CSRFToken': root.dataset.csrf, 'X-Requested-With': 'fetch' }, headers), body: body })
      .then(function (response) { return response.json(); });
  }

  /* ── One pop-up for every name ── */
  let answered = null;
  function ask(title, go, value, done, withRoom) {
    const form = $('meAskForm');
    form.reset();
    $('meAskTitle').textContent = title;
    $('meAskGo').textContent = go;
    $('meAskError').hidden = true;
    $('meRoomFields').hidden = !withRoom;
    form.name.value = value;
    answered = done;
    $('meAsk').showModal();
    form.name.focus();
  }
  $('meAskForm').addEventListener('submit', function (event) {
    event.preventDefault();
    $('meAskGo').disabled = true;
    answered(this.elements).then(function () { $('meAsk').close(); }, function (error) {
      $('meAskError').textContent = error instanceof TypeError || error instanceof SyntaxError ? 'That did not work. Check your connection and try again.' : error.message;
      $('meAskError').hidden = false;
    }).finally(function () { $('meAskGo').disabled = false; });
  });
  $('meAsk').addEventListener('click', function (event) { if (event.target === this || event.target.closest('[data-close]')) this.close(); });

  /* ── Floors ── */
  $('meFloorRename').addEventListener('click', function () {
    const floor = floors.find(function (f) { return f.id === floorId; });
    ask('Rename floor', 'Save', floor.name, function (form) { return act(root.dataset.floor, { name: form.name.value }, floor.id); });
  });
  $('meFloorDelete').addEventListener('click', function () {
    const floor = floors.find(function (f) { return f.id === floorId; });
    window.showConfirmDialog('Delete ' + floor.name + '?', function () { act(root.dataset.floor, { delete: 1 }, floor.id).catch(complain); });
  });

  /* ── Rooms ── */
  $('meAddRoom').addEventListener('click', function () {
    ask('Add room', 'Add room', '', function (form) {
      return act(root.dataset.roomAdd, {
        name: form.name.value, bed_count: form.bed_count.value, bed_style: form.bed_style.value,
        dorm_gender: form.dorm_gender.value, floor: floorId || '', is_active: 'on',
      });
    }, true);
  });
  function saveRoom() {
    act(root.dataset.room, {
      name: $('meName').value, dorm_gender: $('meGender').value, room_type: $('meType') ? $('meType').value : '',
      floor: room.floor || '', bed_count: room.beds.length, is_active: 'on',
    }, room.id).catch(complain);
  }
  ['meName', 'meGender', 'meType'].forEach(function (id) { if ($(id)) $(id).addEventListener('change', saveRoom); });
  $('meRoomDelete').addEventListener('click', function () {
    window.showConfirmDialog('Delete ' + room.name + ' and its ' + room.beds.length + ' beds? This can\'t be undone.', function () {
      act(root.dataset.roomDelete, {}, room.id).catch(complain);
    });
  });

  /* ── Beds ── */
  root.querySelectorAll('[data-add-beds]').forEach(function (button) {
    button.addEventListener('click', function () {
      button.disabled = true;
      act(root.dataset.bedsAdd, { count: 1, style: button.dataset.addBeds }, room.id).catch(complain).finally(function () { button.disabled = false; });
    });
  });
  $('meBedName').addEventListener('change', function () { act(root.dataset.bed, { label: this.value }, part.id).catch(complain); });
  $('meBedStatus').addEventListener('change', function () { act(root.dataset.bedStatus, { status: this.value }, part.id).catch(complain); });
  $('meBedDelete').addEventListener('click', function () {
    window.showConfirmDialog('Delete bed ' + part.label + '? This can\'t be undone.', function () { act(root.dataset.bedDelete, {}, part.id).catch(complain); });
  });

  window.addEventListener('beforeunload', function (event) { if (dirty || saving) { save(); event.preventDefault(); } });

  RoomScene.load(THREE_URL).then(function () {
    $('mePreview').hidden = false;
    scene = RoomScene.create($('mePreview'), { onBed: function (id) {
      const item = room.beds.find(function (b) { return b.id === id; });
      part = item;
      bed = item.tier === 'upper' ? room.beds.find(function (b) { return b.tier === 'lower' && b.x === item.x && b.y === item.y; }) : item;
      render();
    } });
    preview();
  }, function () { /* the flat editor still works */ });

  const wanted = Number(new URLSearchParams(window.location.search).get('room'));
  room = rooms.find(function (r) { return r.id === wanted; }) || null;
  if (room) floorId = room.floor;
  render();
  if (room) $('meRoom').scrollIntoView({ block: 'start' });
}());
