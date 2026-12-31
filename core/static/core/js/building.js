// The building on the dashboard, now or on one of the coming nights
// (building_views.building_data). From outside, lit windows are rooms with
// guests; touching a floor takes the roof off it, touching a room goes inside,
// and "Open the building" shows every room at once. The buttons beside it say
// what has to be done: touching one makes those beds glow and lists them, each
// with its next step.
(function () {
  'use strict';
  const THREE_URL = document.currentScript.dataset.three;
  const $ = function (id) { return document.getElementById(id); };
  const root = $('building');
  const list = $('blList');
  const EVERY_MS = 60000;
  let data = null;
  let day = ''; // '' is now
  let job = null; // the pressed button: overdue, leaving, arriving, cleaning or free
  let opened = false; // every floor side by side
  let floorIndex = null; // the floor being looked into
  let roomId = null;
  let bedId = null; // the bed touched inside a room
  let scene = null;
  let request = 0;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function plural(count, word) { return count + ' ' + word + (count === 1 ? '' : 's'); }
  function show(iso, options) { return new Date(iso + 'T00:00:00').toLocaleDateString('en-IN', options || { day: 'numeric', month: 'short' }); }
  function nextDay(iso) {
    const date = new Date(iso + 'T00:00:00Z');
    date.setUTCDate(date.getUTCDate() + 1);
    return date.toISOString().slice(0, 10);
  }
  function percent(filled, total) { return total ? Math.round(filled / total * 100) : 0; }
  function isFilled(bed) { return bed.state === 'occupied' || !data.is_now && (bed.state === 'booked' || bed.state === 'held'); }
  function rooms() { return data.floors.reduce(function (all, floor) { return all.concat(floor.rooms); }, []); }
  function filledIn(room) { return room.beds.filter(isFilled).length; }
  function sum(items, count) { return items.reduce(function (total, item) { return total + count(item); }, 0); }
  function say(text, bad) { $('blSay').textContent = text || ''; $('blSay').classList.toggle('is-bad', Boolean(bad)); }

  function jobBeds() {
    if (job === 'free') return rooms().reduce(function (ids, room) { return ids.concat(room.beds.filter(function (bed) { return bed.selectable; }).map(function (bed) { return bed.id; })); }, []);
    const group = data.jobs.find(function (item) { return item.key === job; });
    return group ? group.items.reduce(function (ids, item) { return ids.concat(item.beds); }, []) : [];
  }

  /* ── One line: a name, what is known about it, and its next step ── */
  function button(text, action, primary) {
    const node = el('button', 'ui-btn sm' + (primary ? ' primary' : ''), text);
    node.type = 'button';
    node.addEventListener('click', action);
    return node;
  }
  function row(title, note, action, bad) {
    const node = el('div', 'bl-row');
    const text = el('div');
    text.append(el('b', '', title), el('small', bad ? 'is-bad' : '', note));
    node.append(text);
    if (action) {
      action.setAttribute('aria-label', action.textContent + ': ' + title);
      node.append(action);
    }
    return node;
  }
  function link(text, url) {
    const node = el('a', 'ui-btn sm', text);
    node.href = url;
    return node;
  }
  function postTo(text, url) {
    const form = el('form');
    form.method = 'post';
    form.action = url;
    const token = el('input');
    token.type = 'hidden';
    token.name = 'csrfmiddlewaretoken';
    token.value = root.dataset.csrf;
    form.append(token, el('button', 'ui-btn sm primary', text));
    return form;
  }
  function readyButton(ids) {
    return button('Mark ready', function () {
      this.disabled = true;
      fetch(root.dataset.status, {
        method: 'POST', headers: { 'X-CSRFToken': root.dataset.csrf, 'X-Requested-With': 'fetch' },
        body: new URLSearchParams(ids.map(function (id) { return ['bed_ids', id]; }).concat([['status', 'available']])),
      }).then(function (response) { return response.json(); }).then(function (answer) {
        if (!answer.ok) throw new Error(answer.error);
        return load(ids.length === 1 ? 'The bed is ready.' : 'The beds are ready.');
      }).catch(function (error) {
        say(error instanceof SyntaxError || error instanceof TypeError ? 'That did not work. Check your connection and try again.' : error.message, true);
        draw();
      });
    }, true);
  }
  function bookButton(id) {
    return button('Book', function () {
      const query = new URLSearchParams({ beds: id, check_in: data.day, checkout: nextDay(data.day) });
      BookingForm.open(root.dataset.book + '?' + query, { onDone: load });
    }, true);
  }
  function bedRow(bed) {
    const tier = bed.tier === 'upper' ? 'Upper bunk · ' : bed.tier === 'lower' ? 'Lower bunk · ' : '';
    let note = bed.state_label;
    const overdue = data.jobs.some(function (group) {
      return group.key === 'overdue' && group.items.some(function (item) { return item.beds.indexOf(bed.id) !== -1; });
    });
    if (bed.guest) note = bed.guest + (overdue ? ' · overdue' : bed.until ? ' · until ' + show(bed.until) : '');
    const action = bed.state === 'cleaning' && data.is_now ? readyButton([bed.id])
      : bed.selectable ? bookButton(bed.id) : bed.url ? link('Open', bed.url) : null;
    const node = row(bed.label, tier + note, action, overdue);
    node.classList.toggle('is-touched', bed.id === bedId);
    return node;
  }

  /* ── Drawing ── */
  const toggle = el('button', 'ui-btn bl-toggle', 'Open the building');
  toggle.type = 'button';
  toggle.addEventListener('click', function () {
    opened = !(opened || job !== null || floorIndex !== null || roomId !== null);
    floorIndex = roomId = bedId = job = null;
    say('');
    draw();
  });

  function drawHead() {
    const night = data.nights.find(function (item) { return item.date === data.day; });
    $('blTitle').textContent = data.is_now ? 'Your building now' : 'Night of ' + show(data.day, { weekday: 'long', day: 'numeric', month: 'long' });
    $('blCount').textContent = night.filled + ' of ' + plural(data.total, 'bed') + (data.is_now ? ' occupied' : ' taken') + (scene ? ' · lit windows have guests' : '');
    $('blPercent').textContent = percent(night.filled, data.total) + '%';
  }

  function drawNights() {
    const strip = $('blNights');
    const focused = strip.contains(document.activeElement);
    const left = strip.scrollLeft;
    strip.replaceChildren.apply(strip, data.nights.map(function (night, index) {
      const share = percent(night.filled, data.total);
      const node = el('button', 'bl-night');
      node.type = 'button';
      node.setAttribute('aria-pressed', String(night.date === data.day));
      node.setAttribute('aria-label', (index ? show(night.date, { weekday: 'long', day: 'numeric', month: 'long' }) : 'Now') + ', ' + share + '% full');
      const bar = el('span', 'bl-bar');
      const fill = el('i');
      fill.style.height = share + '%';
      bar.append(fill);
      node.append(el('small', '', index ? show(night.date, { weekday: 'short' }) : 'Now'), el('b', '', show(night.date, { day: 'numeric' })), bar, el('small', '', share + '%'));
      node.addEventListener('click', function () { day = index ? night.date : ''; load(); });
      return node;
    }));
    strip.scrollLeft = left;
    if (focused) strip.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
  }

  function drawJobs() {
    const free = sum(rooms(), function (room) { return room.free; });
    const items = data.jobs.filter(function (group) { return data.is_now || group.key === 'leaving' || group.key === 'arriving'; })
      .map(function (group) { return [group.key, group.label, group.items.length]; }).concat([['free', 'Free beds', free]]);
    const focused = $('blJobs').contains(document.activeElement) && document.activeElement.dataset.job;
    $('blJobs').replaceChildren.apply($('blJobs'), items.map(function (item) {
      const node = el('button', 'bl-job is-' + item[0] + (item[2] ? '' : ' is-none'));
      node.type = 'button';
      node.dataset.job = item[0];
      node.setAttribute('aria-pressed', String(job === item[0]));
      node.append(el('b', '', item[2]), el('span', '', item[1]));
      node.addEventListener('click', function () {
        job = job === item[0] ? null : item[0];
        floorIndex = roomId = bedId = null;
        say('');
        draw();
      });
      return node;
    }));
    if (focused) { const twin = $('blJobs').querySelector('[data-job="' + focused + '"]'); if (twin) twin.focus({ preventScroll: true }); }
  }

  function roomButton(room, note) {
    const node = el('button', 'bl-room');
    node.type = 'button';
    const meter = el('span', 'bl-meter');
    const fill = el('i');
    fill.style.width = percent(filledIn(room), room.total) + '%';
    meter.append(fill);
    node.append(el('b', '', room.name), meter, el('small', '', note));
    node.addEventListener('click', function () { openRoom(room.id); });
    return node;
  }

  function drawList() {
    const room = rooms().find(function (item) { return item.id === roomId; });
    const parts = [];
    if (room) {
      const head = el('div', 'bl-room-head');
      const back = button('←', function () { openRoom(null); });
      back.setAttribute('aria-label', 'Back');
      const title = el('div');
      title.append(el('b', '', room.name), el('small', '', room.gender_label + ' dorm · ' + filledIn(room) + ' of ' + plural(room.total, 'bed') + (data.is_now ? ' occupied' : ' taken')));
      head.append(back, title);
      parts.push(head);
      room.beds.forEach(function (bed) { parts.push(bedRow(bed)); });
      if (!room.beds.length) parts.push(el('p', 'bl-empty', 'This room has no beds yet.'));
    } else if (job && job !== 'free') {
      const items = data.jobs.find(function (group) { return group.key === job; }).items;
      items.forEach(function (item) {
        const action = job === 'cleaning' ? readyButton(item.beds) : item.post ? postTo(item.action, item.url) : link(item.action, item.url);
        parts.push(row(item.title, item.note, action, item.bad));
      });
      if (!items.length) parts.push(el('p', 'bl-empty', { overdue: 'Nobody is overdue.', leaving: 'Nobody leaves on this day.', arriving: 'Nobody arrives on this day.', cleaning: 'Every bed is clean.' }[job]));
    } else {
      // Highest floor first, the way the building stands.
      const floors = floorIndex === null || job ? data.floors.slice().reverse() : [data.floors[floorIndex]];
      floors.forEach(function (floor) {
        const shown = floor.rooms.filter(function (item) { return job !== 'free' || item.free; });
        if (!shown.length) return;
        const single = floors.length === 1 && floorIndex !== null;
        const head = el('button', 'bl-floor');
        head.type = 'button';
        if (single) {
          head.setAttribute('aria-label', 'Back to the building');
          head.append(el('span', '', '←'));
        }
        head.addEventListener('click', function () { openFloor(single ? null : data.floors.indexOf(floor)); });
        head.append(el('b', '', floor.name), el('small', '', job === 'free' ? sum(shown, function (item) { return item.free; }) + ' free' : floor.note));
        parts.push(head);
        shown.forEach(function (item) { parts.push(roomButton(item, job === 'free' ? item.free + ' free' : filledIn(item) + ' of ' + item.total)); });
      });
      if (!parts.length) parts.push(el('p', 'bl-empty', 'No free beds.'));
    }
    list.replaceChildren.apply(list, parts);
  }

  function draw() {
    const marked = job ? jobBeds() : [];
    const word = { overdue: 'overdue', leaving: 'leaving', arriving: 'arriving', cleaning: 'to clean', free: 'free' }[job];
    data.floors.forEach(function (floor) {
      floor.note = percent(sum(floor.rooms, filledIn), sum(floor.rooms, function (room) { return room.total; })) + '% full';
      floor.rooms.forEach(function (room) {
        const hits = room.beds.filter(function (bed) { return marked.indexOf(bed.id) !== -1; }).length;
        room.share = room.total ? filledIn(room) / room.total : 0;
        room.note = job ? (hits ? hits + ' ' + word : '') : room.free ? room.free + ' free' : 'Full';
      });
    });
    drawHead();
    drawNights();
    drawJobs();
    drawList();
    const inside = opened || job !== null || floorIndex !== null || roomId !== null;
    toggle.textContent = inside ? 'Close the building' : 'Open the building';
    if (scene) scene.update({ floors: data.floors, floor: floorIndex, room: roomId, open: opened || job !== null, marked: bedId ? [bedId] : marked });
  }

  function openFloor(index) {
    floorIndex = index;
    roomId = bedId = job = null;
    say('');
    draw();
    list.scrollTop = 0;
  }
  function openRoom(id) {
    // From outside, going back out of a room leads to its floor first.
    if (id !== null && !job && !opened) floorIndex = data.floors.findIndex(function (floor) { return floor.rooms.some(function (room) { return room.id === id; }); });
    roomId = id;
    bedId = null;
    say('');
    draw();
    list.scrollTop = 0;
  }
  function openBed(id) {
    bedId = bedId === id ? null : id;
    draw();
    const touched = list.querySelector('.is-touched');
    if (!touched) return;
    if (window.matchMedia('(max-width: 1100px)').matches) touched.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    else list.scrollTop = touched.offsetTop - list.offsetTop - 60;
  }

  function load(message) {
    request += 1;
    const mine = request;
    return fetch(root.dataset.url + (day ? '?day=' + day : ''), { headers: { 'X-Requested-With': 'fetch' } }).then(function (response) {
      return response.json().then(function (answer) {
        if (!response.ok) throw new Error(answer.error);
        return answer;
      });
    }).then(function (answer) {
      if (mine !== request) return;
      data = answer;
      if (job && !data.is_now && (job === 'overdue' || job === 'cleaning')) job = null;
      if (!rooms().some(function (room) { return room.id === roomId; })) roomId = bedId = null;
      if (!data.floors[floorIndex]) floorIndex = null;
      say(message);
      draw();
    }).catch(function (error) {
      if (mine === request) say(error instanceof SyntaxError || error instanceof TypeError ? 'Could not load the building. Reload the page.' : error.message, true);
    });
  }

  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || !root.contains(document.activeElement)) return;
    if (roomId !== null) openRoom(null);
    else if (floorIndex !== null) openFloor(null);
  });
  // Keep it live, but never under someone's hands or in a hidden tab.
  setInterval(function () {
    if (data && !document.hidden && !BookingForm.isOpen() && !list.contains(document.activeElement)) load($('blSay').textContent);
  }, EVERY_MS);

  load();
  new IntersectionObserver(function (entries, observer) {
    if (!entries.some(function (entry) { return entry.isIntersecting; })) return;
    observer.disconnect();
    RoomScene.load(THREE_URL).then(function () {
      scene = RoomScene.create($('blStage'), { onRoom: openRoom, onBed: openBed, onFloor: openFloor, shell: function (floors) {
        return BuildingShell.make(floors, root.dataset.name);
      } });
      if (scene) $('blStage').append(toggle);
    }).catch(function () { scene = null; }).then(function () {
      root.classList.toggle('is-flat', !scene); // without WebGL the lists do the same job
      if (scene && data) draw();
    });
  }).observe($('blStage'));
}());
