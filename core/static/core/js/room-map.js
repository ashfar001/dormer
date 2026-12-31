// Room map: a top view of every floor beside a realistic 3D view
// (room-scene.js). Touching a room in either one goes inside to its beds.
// Used by the Room Map page, bookings, check-in and room change.
//
//   const map = RoomMap.mount(element, {
//     url: '/rooms-beds/map/data/', params: { start, end, purpose, … },
//     limit: 3,              // how many beds must be picked (omit = any number)
//     selected: [4, 9],      // bed ids picked at the start
//     onChange(ids, beds) {},
//     onTaken(bed) {},       // a taken bed was touched; return true if handled
//     roomTools(room) {},    // extra buttons beside an open room's name
//   });
//   map.setParams({ start: '2026-01-05' }); map.setLimit(2); map.selected();
//   map.select([4]); map.showBed(4);
//
// The picture is for pointing; the bed buttons under it do the same job for
// keyboards and screen readers. Without WebGL the room is drawn flat instead.
(function () {
  'use strict';
  const THREE_URL = document.currentScript.dataset.three;
  const SVG = 'http://www.w3.org/2000/svg';
  const U = 22; // pixels per room-grid cell before the picture is scaled
  const COS = 0.866;
  const SIN = 0.5;
  const WALL = 4.4;
  const MARKS = { occupied: '✕', booked: '◷', held: '◷', cleaning: '≈', maintenance: '⊘', blocked: '⊘', locked: '🔒' };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function svg(tag, attributes, parent) {
    const node = document.createElementNS(SVG, tag);
    Object.keys(attributes || {}).forEach(function (name) { node.setAttribute(name, attributes[name]); });
    if (parent) parent.appendChild(node);
    return node;
  }

  function bedSize(bed) { return bed.rotation === 90 ? [4, 2] : [2, 4]; }

  function shortDate(iso) {
    return new Date(iso + 'T00:00:00').toLocaleDateString('en-IN', { day: 'numeric', month: 'short' });
  }

  function plural(count, word) { return count + ' ' + word + (count === 1 ? '' : 's'); }

  function point(x, y, z) { return [(x - y) * COS * U, (x + y) * SIN * U - z * U]; }

  function polygon(points, className, parent) {
    return svg('polygon', {
      class: className,
      points: points.map(function (p) { return point(p[0], p[1], p[2]).map(function (n) { return n.toFixed(1); }).join(','); }).join(' '),
    }, parent);
  }

  function box(x, y, w, d, low, high, name, parent) {
    polygon([[x, y + d, low], [x + w, y + d, low], [x + w, y + d, high], [x, y + d, high]], name + '-front', parent);
    polygon([[x + w, y, low], [x + w, y + d, low], [x + w, y + d, high], [x + w, y, high]], name + '-side', parent);
    polygon([[x, y, high], [x + w, y, high], [x + w, y + d, high], [x, y + d, high]], name + '-top', parent);
  }

  function label(text, at, className, parent) {
    const p = point(at[0], at[1], at[2]);
    svg('text', { x: p[0].toFixed(1), y: p[1].toFixed(1), class: className }, parent).textContent = text;
  }

  function drawRoom(room, isSelected, onPick) {
    const C = room.columns;
    const R = room.rows;
    const left = -R * COS * U - 8;
    const width = (C + R) * COS * U + 16;
    const top = -WALL * U - 8;
    const height = (C + R) * SIN * U + WALL * U + 26;
    const picture = svg('svg', { class: 'rm-iso', viewBox: [left, top, width, height].map(Math.round).join(' '), 'aria-hidden': 'true' });
    picture.style.minWidth = Math.min(Math.round(width * 0.62), 1400) + 'px';

    polygon([[0, 0, 0], [C, 0, 0], [C, R, 0], [0, R, 0]], 'rm-floor', picture);
    polygon([[0, 0, 0], [C, 0, 0], [C, 0, WALL], [0, 0, WALL]], 'rm-wall', picture);
    polygon([[0, 0, 0], [0, R, 0], [0, R, WALL], [0, 0, WALL]], 'rm-wall rm-wall-dark', picture);

    const mid = { top: [C / 2, 0], bottom: [C / 2, R], left: [0, R / 2], right: [C, R / 2] }[room.door];
    if (room.door === 'top') polygon([[mid[0] - 1, 0, 0], [mid[0] + 1, 0, 0], [mid[0] + 1, 0, 3.4], [mid[0] - 1, 0, 3.4]], 'rm-door', picture);
    else if (room.door === 'left') polygon([[0, mid[1] - 1, 0], [0, mid[1] + 1, 0], [0, mid[1] + 1, 3.4], [0, mid[1] - 1, 3.4]], 'rm-door', picture);
    else if (room.door === 'bottom') polygon([[mid[0] - 1, R - 0.7, 0], [mid[0] + 1, R - 0.7, 0], [mid[0] + 1, R, 0], [mid[0] - 1, R, 0]], 'rm-door', picture);
    else polygon([[C - 0.7, mid[1] - 1, 0], [C, mid[1] - 1, 0], [C, mid[1] + 1, 0], [C - 0.7, mid[1] + 1, 0]], 'rm-door', picture);

    room.beds.slice().sort(function (a, b) {
      const sa = bedSize(a);
      const sb = bedSize(b);
      return (a.x + a.y + (sa[0] + sa[1]) / 2) - (b.x + b.y + (sb[0] + sb[1]) / 2) || (a.tier === 'upper') - (b.tier === 'upper');
    }).forEach(function (bed) {
      const size = bedSize(bed);
      const w = size[0];
      const d = size[1];
      const upper = bed.tier === 'upper';
      const chosen = isSelected(bed.id);
      const state = chosen ? 'selected' : bed.selectable ? bed.state : bed.state === 'free' ? 'unavailable' : bed.state;
      const g = svg('g', { class: 'rm-bed is-' + state + (bed.selectable ? ' is-open' : ''), 'data-bed-id': bed.id }, picture);
      const low = upper ? 2.5 : 0.35;
      const high = low + 0.65;
      if (upper) {
        [[bed.x + 0.1, bed.y + 0.1], [bed.x + w - 0.1, bed.y + 0.1], [bed.x + 0.1, bed.y + d - 0.1], [bed.x + w - 0.1, bed.y + d - 0.1]].forEach(function (post) {
          const from = point(post[0], post[1], 0);
          const to = point(post[0], post[1], 3.7);
          svg('line', { class: 'rm-post', x1: from[0], y1: from[1], x2: to[0], y2: to[1] }, g);
        });
      }
      box(bed.x + 0.12, bed.y + 0.12, w - 0.24, d - 0.24, low, high, 'rm-mattress', g);
      // Pillow at the end nearest the wall.
      const lengthways = d > w;
      const atStart = lengthways ? bed.y + d / 2 < R / 2 : bed.x + w / 2 < C / 2;
      const px = lengthways ? bed.x + 0.4 : atStart ? bed.x + 0.3 : bed.x + w - 1.1;
      const py = lengthways ? (atStart ? bed.y + 0.3 : bed.y + d - 1.1) : bed.y + 0.4;
      box(px, py, lengthways ? w - 0.8 : 0.8, lengthways ? 0.8 : d - 0.8, high, high + 0.18, 'rm-pillow', g);
      const text = (chosen ? '✓ ' : MARKS[state] ? MARKS[state] + ' ' : '') + bed.label;
      // The bunk above hides a lower bed's top, so its name goes on the front.
      if (bed.tier === 'lower') label(text, [bed.x + w / 2, bed.y + d, low + 0.12], 'rm-bed-label', g);
      else label(text, [bed.x + w / 2, bed.y + d / 2, high], 'rm-bed-label', g);
      g.addEventListener('click', function () { onPick(bed.id); });
    });
    return picture;
  }

  function drawMini(room, isSelected) {
    const mini = svg('svg', { class: 'rm-mini', viewBox: '0 0 ' + room.columns + ' ' + room.rows, 'aria-hidden': 'true', preserveAspectRatio: 'none' });
    room.beds.forEach(function (bed) {
      if (bed.tier === 'upper') return;
      const size = bedSize(bed);
      const above = room.beds.find(function (other) { return other.tier === 'upper' && other.x === bed.x && other.y === bed.y; });
      (above ? [bed, above] : [bed]).forEach(function (item, index, stack) {
        const half = size[0] / stack.length;
        svg('rect', {
          x: bed.x + 0.15 + index * half, y: bed.y + 0.2, width: half - 0.3, height: size[1] - 0.4, rx: 0.3,
          class: 'rm-dot is-' + (isSelected(item.id) ? 'selected' : item.selectable ? 'free' : 'taken'),
        }, mini);
      });
    });
    return mini;
  }

  function mount(root, options) {
    const params = Object.assign({}, options.params);
    let limit = options.limit || Infinity;
    let picked = (options.selected || []).map(Number);
    let floors = [];
    let floorIndex = null; // null: every floor
    let scene = null;
    let flat = !window.RoomScene || !THREE_URL;
    let roomId = null;
    let request = 0;
    let started = false;

    root.classList.add('rm');
    const status = el('p', 'rm-status');
    status.setAttribute('role', 'status');
    const chips = el('div', 'rm-chips');
    const tabs = el('div', 'rm-floors');
    const plan = el('div', 'rm-plan-wrap');
    const roomPanel = el('section', 'rm-room');
    const head = el('div', 'rm-room-head');
    const stage = el('div', 'rm-stage');
    const beds = el('div', 'rm-beds');
    roomPanel.append(head, stage, beds);
    const body = el('div', 'rm-body');
    body.append(plan, roomPanel);
    const legend = el('div', 'rm-legend');
    [['free', 'Free'], ['selected', 'Selected ✓'], ['occupied', 'Occupied ✕'], ['booked', 'Booked ◷'], ['cleaning', 'Cleaning ≈'], ['locked', 'Locked 🔒'], ['blocked', 'Out of use ⊘']].forEach(function (item) {
      const entry = el('span', '', item[1]);
      entry.prepend(el('i', 'rm-key is-' + item[0]));
      legend.appendChild(entry);
    });
    root.replaceChildren(chips, status, tabs, body, legend);

    function allRooms() { return floors.reduce(function (list, floor) { return list.concat(floor.rooms); }, []); }
    function findBed(id) {
      const rooms = allRooms();
      for (let i = 0; i < rooms.length; i += 1) {
        const bed = rooms[i].beds.find(function (item) { return item.id === id; });
        if (bed) return Object.assign({ room: rooms[i] }, bed);
      }
      return null;
    }
    function isSelected(id) { return picked.indexOf(id) !== -1; }
    function say(text, bad) { status.textContent = text; status.classList.toggle('is-bad', Boolean(bad)); }
    function bedName(bed) { return bed.room.name + ' / ' + bed.label; }

    function changed() {
      render();
      if (options.onChange) options.onChange(picked.slice(), picked.map(findBed));
    }

    function toggle(id) {
      const bed = findBed(id);
      if (!bed) return;
      if (isSelected(id)) {
        picked = picked.filter(function (item) { return item !== id; });
        say(bedName(bed) + ' removed.');
      } else if (!bed.selectable) {
        if (!options.onTaken || !options.onTaken(bed)) explain(bed);
        return;
      } else if (limit === 1) {
        picked = [id];
        say(bedName(bed) + ' selected.');
      } else if (picked.length >= limit) {
        say('You already have ' + plural(limit, 'bed') + '. Remove one first.', true);
        return;
      } else {
        picked.push(id);
        say(bedName(bed) + ' selected.');
      }
      changed();
    }

    function explain(bed) {
      let text = bedName(bed) + ': ';
      if (!bed.room.allowed) text += 'this is a ' + bed.room.gender_label.toLowerCase() + ' dorm, so this guest cannot stay here.';
      else if (bed.guest) text += bed.state_label.toLowerCase() + ' by ' + bed.guest + ', ' + shortDate(bed.start) + ' to ' + shortDate(bed.until) + '.';
      else text += bed.state_label.toLowerCase() + '.';
      say(text);
      if (bed.url) {
        const link = el('a', '', ' Open');
        link.href = bed.url;
        if (options.limit) link.target = '_blank'; // don't lose the form being filled in
        status.appendChild(link);
      }
    }

    function autoPick() {
      let need = limit - picked.length;
      const rooms = allRooms().filter(function (room) { return room.free > 0; }).sort(function (a, b) {
        return (b.id === roomId) - (a.id === roomId) || (b.free >= need) - (a.free >= need) || b.free - a.free;
      });
      rooms.forEach(function (room) {
        room.beds.forEach(function (bed) {
          if (need > 0 && bed.selectable && !isSelected(bed.id)) { picked.push(bed.id); need -= 1; }
        });
      });
      if (picked.length && roomId === null) openRoomOf(picked[0]);
      say(need > 0 ? 'Not enough free beds — ' + need + ' more needed.' : 'Beds chosen automatically.', need > 0);
      changed();
    }

    function openRoomOf(id) {
      floors.forEach(function (floor, index) {
        floor.rooms.forEach(function (room) {
          if (room.beds.some(function (bed) { return bed.id === id; })) { floorIndex = floors.length > 1 ? index : null; roomId = room.id; }
        });
      });
    }

    function renderChips() {
      chips.replaceChildren();
      if (options.limit) chips.appendChild(el('strong', '', picked.length + ' of ' + plural(limit, 'bed')));
      picked.forEach(function (id) {
        const bed = findBed(id);
        if (!bed) return;
        const chip = el('button', 'rm-chip', bedName(bed) + ' ✕');
        chip.type = 'button';
        chip.setAttribute('aria-label', 'Remove ' + bedName(bed));
        chip.addEventListener('click', function () { toggle(id); });
        chips.appendChild(chip);
      });
      if (options.limit && picked.length < limit) {
        const auto = el('button', 'ui-btn sm rm-auto', 'Choose for me');
        auto.type = 'button';
        auto.addEventListener('click', autoPick);
        chips.appendChild(auto);
      }
    }

    function count(rooms, name) { return rooms.reduce(function (sum, room) { return sum + room[name]; }, 0); }

    function openRoom(id) {
      roomId = id;
      floors.forEach(function (floor, index) {
        if (floors.length > 1 && floor.rooms.some(function (room) { return room.id === id; })) floorIndex = index;
      });
      render();
      if (window.matchMedia('(max-width: 860px)').matches) roomPanel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }

    function showFloor(index) { floorIndex = index; roomId = null; render(); }

    function renderPlan() {
      tabs.replaceChildren();
      tabs.hidden = floors.length < 2;
      [null].concat(floors.map(function (_floor, index) { return index; })).forEach(function (index) {
        const tab = el('button', index === floorIndex ? 'is-active' : '', index === null ? 'All floors' : floors[index].name);
        tab.type = 'button';
        tab.dataset.floor = String(index);
        tab.setAttribute('aria-pressed', String(index === floorIndex));
        tab.addEventListener('click', function () { showFloor(index); });
        tabs.appendChild(tab);
      });
      if (!floors.length) { plan.replaceChildren(el('p', 'rm-empty', 'No rooms have been added yet.')); return; }
      // Highest floor first, the way a building stands.
      const shown = floorIndex === null ? floors.slice().reverse() : [floors[floorIndex]];
      plan.replaceChildren.apply(plan, shown.map(planOf));
    }

    function planOf(floor) {
      const box = el('div', 'rm-plan-floor');
      if (floors.length > 1) {
        const title = el('div', 'rm-plan-title');
        title.append(el('strong', '', floor.name), el('span', '', plural(floor.rooms.length, 'room') + ' · ' + count(floor.rooms, 'free') + ' of ' + plural(count(floor.rooms, 'total'), 'bed') + ' free'));
        box.appendChild(title);
      }
      const columns = Math.max.apply(null, [8].concat(floor.rooms.map(function (room) { return room.x + room.w; })));
      const rows = Math.max.apply(null, [1].concat(floor.rooms.map(function (room) { return room.y + room.h; })));
      const grid = el('div', 'rm-plan');
      grid.style.gridTemplateColumns = 'repeat(' + columns + ', minmax(15px, 1fr))';
      grid.style.gridTemplateRows = 'repeat(' + rows + ', 1fr)';
      grid.style.aspectRatio = columns + ' / ' + rows;
      grid.style.minWidth = columns * 15 + 'px';
      floor.rooms.forEach(function (room) {
        const button = el('button', 'rm-plan-room door-' + room.door + (room.id === roomId ? ' is-active' : '') + (room.free ? '' : ' is-full') + (room.allowed ? '' : ' is-closed'));
        button.type = 'button';
        button.dataset.roomId = room.id;
        button.style.gridColumn = (room.x + 1) + ' / span ' + room.w;
        button.style.gridRow = (room.y + 1) + ' / span ' + room.h;
        const free = room.allowed ? (room.free ? room.free + ' free' : 'Full') : room.gender_label + ' only';
        button.setAttribute('aria-label', room.name + ', ' + (floors.length > 1 ? floor.name + ', ' : '') + room.gender_label + ' dorm, ' + free + ', ' + plural(room.total, 'bed'));
        button.setAttribute('aria-pressed', String(room.id === roomId));
        const caption = el('span', 'rm-plan-caption');
        caption.append(el('strong', '', room.name), el('span', '', free));
        button.append(drawMini(room, isSelected), caption);
        button.addEventListener('click', function () { openRoom(room.id); });
        grid.appendChild(button);
      });
      box.appendChild(grid);
      return box;
    }

    function renderRoom() {
      const room = allRooms().find(function (item) { return item.id === roomId; });
      roomPanel.hidden = !floors.length;
      head.replaceChildren();
      const title = el('div');
      if (room) {
        const floor = floors.find(function (item) { return item.rooms.indexOf(room) !== -1; });
        const back = el('button', 'ui-btn sm rm-back', floors.length > 1 ? '← ' + floor.name : '← All rooms');
        back.type = 'button';
        back.dataset.back = '1';
        back.addEventListener('click', function () { showFloor(floors.length > 1 ? floorIndex : null); });
        const doubles = room.beds.filter(function (bed) { return bed.tier === 'upper'; }).length;
        title.append(el('h3', '', room.name), el('span', '', room.gender_label + ' dorm · ' + room.free + ' of ' + plural(room.total, 'bed') + ' free' + (doubles ? ' · ' + plural(doubles, 'double-decker') : '')));
        head.append(back, title);
        if (options.roomTools) head.append.apply(head, options.roomTools(room));
      } else {
        const rooms = floorIndex === null ? allRooms() : floors[floorIndex].rooms;
        title.append(el('h3', '', floorIndex !== null ? floors[floorIndex].name : floors.length > 1 ? 'All floors' : 'All rooms'),
          el('span', '', 'Touch a room to go inside · ' + count(rooms, 'free') + ' of ' + plural(count(rooms, 'total'), 'bed') + ' free'));
        head.append(title);
      }

      if (scene) scene.update({ floors: floors, floor: floorIndex, room: roomId, selected: picked });
      else if (flat) stage.replaceChildren(room ? drawRoom(room, isSelected, toggle) : el('p', 'rm-empty', 'Touch a room on the plan to see its beds.'));
      stage.classList.toggle('is-flat', flat);

      beds.replaceChildren();
      if (!room) return;
      if (!room.beds.length) { beds.appendChild(el('p', 'rm-empty', 'This room has no beds yet.')); return; }
      const list = el('div', 'rm-list');
      list.setAttribute('role', 'group');
      list.setAttribute('aria-label', 'Beds in ' + room.name);
      const done = [];
      room.beds.forEach(function (bed) {
        if (done.indexOf(bed.id) !== -1) return;
        const mate = bed.tier === 'single' ? null : room.beds.find(function (other) {
          return other.id !== bed.id && other.x === bed.x && other.y === bed.y;
        });
        if (!mate) { list.appendChild(bedButton(bed)); return; }
        // Shown the way they stand: upper on top of lower.
        done.push(mate.id);
        const pair = el('div', 'rm-list-bunk');
        pair.setAttribute('role', 'group');
        pair.setAttribute('aria-label', 'Double-decker');
        pair.append.apply(pair, (bed.tier === 'upper' ? [bed, mate] : [mate, bed]).map(bedButton));
        list.appendChild(pair);
      });
      beds.appendChild(list);
    }

    function bedButton(bed) {
      const chosen = isSelected(bed.id);
      const state = chosen ? 'selected' : bed.selectable ? bed.state : bed.state === 'free' ? 'unavailable' : bed.state;
      const button = el('button', 'rm-list-bed is-' + state);
      button.type = 'button';
      button.dataset.bedId = bed.id;
      button.setAttribute('aria-pressed', String(chosen));
      const detail = chosen ? '✓ Selected' : state === 'unavailable' ? 'Not allowed'
        : bed.until && !bed.selectable ? bed.state_label + ' to ' + shortDate(bed.until) : bed.state_label;
      button.append(el('strong', '', bed.label), el('span', '', (bed.tier === 'single' ? '' : bed.tier === 'upper' ? 'Upper · ' : 'Lower · ') + detail));
      button.addEventListener('click', function () { toggle(bed.id); });
      return button;
    }

    function render() {
      // Rebuilding replaces the focused button, so put focus back on its twin.
      const active = root.contains(document.activeElement) ? document.activeElement : null;
      const selector = active && (active.dataset.bedId ? '.rm-list-bed[data-bed-id="' + active.dataset.bedId + '"]'
        : active.dataset.roomId ? '.rm-plan-room[data-room-id="' + active.dataset.roomId + '"]'
          : active.dataset.floor ? '.rm-floors [data-floor="' + active.dataset.floor + '"]' : active.dataset.back ? '.rm-back' : null);
      renderChips();
      renderPlan();
      renderRoom();
      const target = selector && root.querySelector(selector);
      if (target) target.focus({ preventScroll: true });
    }

    function load(message) {
      if (!started) return;
      request += 1;
      const mine = request;
      root.setAttribute('aria-busy', 'true');
      const query = new URLSearchParams();
      Object.keys(params).forEach(function (key) { if (params[key]) query.set(key, params[key]); });
      fetch(options.url + '?' + query, { headers: { 'X-Requested-With': 'XMLHttpRequest' } }).then(function (response) {
        return response.json().then(function (data) {
          if (!response.ok) throw new Error(data.error || 'Could not load the rooms.');
          return data;
        });
      }).then(function (data) {
        if (mine !== request) return;
        floors = data.floors;
        if (floorIndex !== null && !floors[floorIndex]) floorIndex = null;
        const lost = picked.filter(function (id) { const bed = findBed(id); return !bed || !bed.selectable; });
        const names = lost.map(findBed).filter(Boolean).map(bedName);
        picked = picked.filter(function (id) { return lost.indexOf(id) === -1; });
        if (roomId === null && picked.length) openRoomOf(picked[0]);
        say(names.length ? names.join(', ') + (names.length === 1 ? ' is' : ' are') + ' not free for these dates and was removed.' : message || '', names.length > 0);
        changed();
      }).catch(function (error) {
        if (mine === request) say(error instanceof SyntaxError ? 'Could not load the rooms. Reload the page.' : error.message, true);
      }).finally(function () { if (mine === request) root.removeAttribute('aria-busy'); });
    }

    // Load only once visible: most of these sit inside a closed dialog.
    new IntersectionObserver(function (entries, observer) {
      if (!entries.some(function (entry) { return entry.isIntersecting; })) return;
      observer.disconnect();
      started = true;
      load();
      if (flat) return;
      RoomScene.load(THREE_URL).then(function () {
        scene = RoomScene.create(stage, { onRoom: openRoom, onBed: toggle });
        flat = !scene;
      }, function () { flat = true; }).then(function () { if (floors.length) render(); });
    }).observe(root);
    say('Loading rooms…');

    return {
      setParams: function (next) { Object.assign(params, next); load(); },
      setLimit: function (next) {
        limit = options.limit = next;
        picked = picked.slice(0, limit);
        if (started) changed();
      },
      selected: function () { return picked.slice(); },
      select: function (ids, tell) { picked = ids.map(Number); if (floors.length) (tell ? changed : render)(); },
      reload: load,
      showBed: function (id) { openRoomOf(id); if (floors.length) render(); },
      clear: function () { picked = []; changed(); },
    };
  }

  window.RoomMap = { mount: mount };
}());
