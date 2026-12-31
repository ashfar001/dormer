// Room Map page: pick beds on the map, then book them, lock them for the dates
// or mark them (cleaning, maintenance …). Touching a taken bed says why.
(function () {
  'use strict';
  const $ = function (id) { return document.getElementById(id); };
  const page = $('roomMapPage');
  const dates = $('roomMapDates');
  const dialog = $('rmBed');
  let about = null; // the beds the pop-up is for

  function el(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  }
  function plural(count) { return count + (count === 1 ? ' bed' : ' beds'); }
  function show(iso) { return new Date(iso + 'T00:00:00').toLocaleDateString('en-IN', { day: 'numeric', month: 'short' }); }
  function nextDay(value) {
    const day = new Date(value + 'T00:00:00Z');
    day.setUTCDate(day.getUTCDate() + 1);
    return day.toISOString().slice(0, 10);
  }

  const map = RoomMap.mount($('roomMap'), {
    url: page.dataset.map,
    params: { start: dates.start.value, end: dates.end.value },
    onChange: function (ids) {
      $('roomMapBar').hidden = !ids.length;
      $('roomMapCount').textContent = plural(ids.length);
      $('roomMapBook').href = page.dataset.book + '?' + new URLSearchParams({ beds: ids.join(','), check_in: dates.start.value, checkout: dates.end.value });
    },
    onTaken: function (bed) {
      if (!bed.room.allowed) return false;
      open([bed.id], bed.room.name + ' / ' + bed.label, bed.state_label + (bed.guest ? ': ' + bed.guest : '') + (bed.start ? ', ' + show(bed.start) + ' to ' + show(bed.until) : ''), {
        marks: !(bed.state === 'occupied' && bed.url), url: bed.url, lock: bed.lock_id,
      });
      return true;
    },
    roomTools: function (room) {
      const free = room.beds.filter(function (bed) { return bed.selectable; }).map(function (bed) { return bed.id; });
      const picked = map.selected();
      const every = free.length && free.every(function (id) { return picked.indexOf(id) !== -1; });
      const all = el('button', 'ui-btn sm', every ? 'Clear' : 'Select all free');
      all.type = 'button';
      all.disabled = !free.length;
      all.addEventListener('click', function () {
        const others = picked.filter(function (id) { return free.indexOf(id) === -1; });
        map.select(every ? others : others.concat(free), true);
      });
      const tools = [all];
      if (page.dataset.edit) {
        const edit = el('a', 'ui-btn sm', 'Edit room');
        edit.href = page.dataset.edit + '?room=' + room.id;
        tools.push(edit);
        $('rmEditTab').href = edit.href;
      }
      return tools;
    },
  });

  function open(ids, title, info, options) {
    about = { ids: ids, lock: options.lock };
    $('rmBedTitle').textContent = title;
    $('rmBedInfo').textContent = info;
    $('rmBedError').hidden = true;
    $('rmMarks').hidden = !options.marks;
    $('rmLockForm').hidden = !options.locking;
    $('rmUnlock').hidden = !options.lock;
    $('rmBedOpen').hidden = !options.url;
    $('rmBedFoot').hidden = !options.lock && !options.url;
    if (options.url) $('rmBedOpen').href = options.url;
    dialog.showModal();
  }

  function send(url, data) {
    $('rmBedError').hidden = true;
    fetch(url, { method: 'POST', headers: { 'X-CSRFToken': page.dataset.csrf, 'X-Requested-With': 'fetch' }, body: new URLSearchParams(data) })
      .then(function (response) { return response.json(); })
      .then(function (answer) {
        if (!answer.ok) throw new Error(answer.error);
        dialog.close();
        map.select([], true);
        map.reload(answer.message);
      })
      .catch(function (error) {
        $('rmBedError').textContent = error instanceof SyntaxError || error instanceof TypeError ? 'That did not work. Check your connection and try again.' : error.message;
        $('rmBedError').hidden = false;
      });
  }
  function bedList(name) { return about.ids.map(function (id) { return [name, id]; }); }

  $('roomMapMark').addEventListener('click', function () { open(map.selected(), 'Mark ' + plural(map.selected().length), 'This stays until you change it.', { marks: true }); });
  $('roomMapLock').addEventListener('click', function () {
    open(map.selected(), 'Lock ' + plural(map.selected().length), show(dates.start.value) + ' to ' + show(dates.end.value) + '. Nobody can book them on these nights.', { locking: true });
  });
  $('rmMarks').addEventListener('click', function (event) {
    const button = event.target.closest('button');
    if (button) send(page.dataset.status, bedList('bed_ids').concat([['status', button.value]]));
  });
  $('rmLockForm').addEventListener('submit', function (event) {
    event.preventDefault();
    send(page.dataset.lock, bedList('beds').concat([['start', dates.start.value], ['end', dates.end.value], ['reason', this.reason.value]]));
    this.reset();
  });
  $('rmUnlock').addEventListener('click', function () { send(page.dataset.unlock.replace('/0/', '/' + about.lock + '/'), []); });
  dialog.addEventListener('click', function (event) { if (event.target === dialog || event.target.closest('[data-close]')) dialog.close(); });

  dates.addEventListener('submit', function (event) { event.preventDefault(); });
  dates.addEventListener('change', function (event) {
    if (!dates.start.value) return;
    if (event.target === dates.start && dates.end.value <= dates.start.value) dates.end.value = nextDay(dates.start.value);
    if (dates.end.value) map.setParams({ start: dates.start.value, end: dates.end.value });
  });
}());
