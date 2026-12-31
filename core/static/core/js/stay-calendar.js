// Stay Calendar: the day strip, the 3D building and the bed timeline all show
// one choice: a day, or the beds and nights picked for a booking or a lock.
// Dragging is in the "Dragging" part; the server checks every change again.
(function () {
  'use strict';
  const page = document.getElementById('stayCalendar');
  let items = JSON.parse(document.getElementById('scItems').textContent);
  const today = page.dataset.today;
  const $ = function (id) { return document.getElementById(id); };
  const all = function (selector) { return Array.from(page.querySelectorAll(selector)); };
  let day = page.dataset.day;
  let picked = { beds: [], start: null, end: null }; // end is the checkout day
  let map = null;
  let drag = null; // see "Dragging"
  let pending = null; // a dropped bar waiting for Save
  // The box with the form or a guest is only there while nights or a guest
  // are chosen: in the menu's place on wide screens, a bottom sheet on others.
  const wide = window.matchMedia('(min-width: 1101px)');

  function shift(iso, by) {
    const date = new Date(iso + 'T00:00:00Z');
    date.setUTCDate(date.getUTCDate() + by);
    return date.toISOString().slice(0, 10);
  }
  function show(iso, options) {
    return new Date(iso + 'T00:00:00').toLocaleDateString('en-IN', options || { day: 'numeric', month: 'short' });
  }
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function plural(count, word) { return count + ' ' + word + (count === 1 ? '' : 's'); }
  function nights() { return Math.round((new Date(picked.end) - new Date(picked.start)) / 864e5); }

  /* ── The chosen day ── */
  function agenda() {
    const groups = [
      ['Arriving', items.filter(function (i) { return i.start === day && i.kind !== 'left' && i.kind !== 'locked'; }), 'is-booked'],
      ['Leaving', items.filter(function (i) { return i.checkout === day && i.kind !== 'left' && i.kind !== 'overdue' && i.kind !== 'locked'; }), 'is-staying'],
      ['Overdue checkout', day === today ? items.filter(function (i) { return i.kind === 'overdue'; }) : [], 'is-overdue'],
      ['Staying the night', items.filter(function (i) { return i.start < day && i.end > day && i.kind !== 'left' && i.kind !== 'overdue' && i.kind !== 'locked'; }), 'is-staying'],
      ['Locked', items.filter(function (i) { return i.kind === 'locked' && i.start <= day && i.end > day; }), 'is-locked'],
    ];
    const box = $('scAgenda');
    box.replaceChildren(el('h3', '', show(day, { weekday: 'long', day: 'numeric', month: 'long' })));
    let any = false;
    groups.forEach(function (group) {
      if (!group[1].length) return;
      any = true;
      const section = el('section', group[2]);
      section.append(el('h4', '', group[0] + ' · ' + group[1].length));
      group[1].forEach(function (item) {
        const button = el('button');
        button.type = 'button';
        button.append(el('strong', '', item.guest), el('span', '', item.beds.join(', ')));
        button.addEventListener('click', function () { openGuest(item); });
        section.append(button);
      });
      box.append(section);
    });
    if (!any) box.append(el('p', 'sc-quiet', 'No guests on this day.'));
  }

  // On small screens a bottom bar comes first; the sheet opens from it.
  function showBar() { $('scBookBar').hidden = !picked.beds.length || guestBeside() || !$('scQuick').hidden; }
  // The panel takes the menu's place, so nothing in the calendar moves or is
  // covered. With the menu folded to icons it docks on the right instead.
  function placePanel() {
    const menu = document.getElementById('sidebar');
    const width = menu ? menu.getBoundingClientRect().width : 0;
    $('scSide').classList.toggle('is-right', width < 220);
    $('scSide').style.setProperty('--panel', (width < 220 ? 320 : width) + 'px');
  }
  window.addEventListener('resize', placePanel);
  wide.addEventListener('change', function () { draw(); });

  function chooseDay(next) {
    day = next;
    picked = { beds: [], start: null, end: null };
    if (map) { map.select([]); map.setParams({ start: day, end: shift(day, 1) }); }
    draw();
  }

  /* ── Picking nights ── */
  function cellsOf(bed) { return Array.from(page.querySelectorAll('.sc-bed[data-bed="' + bed + '"] .sc-cell')); }
  function isFree(bed, start, end) {
    const wanted = cellsOf(bed).filter(function (cell) { return cell.dataset.date >= start && cell.dataset.date < end; });
    return wanted.length > 0 && wanted.every(function (cell) { return cell.classList.contains('is-free'); });
  }

  function pickNight(bed, date) {
    const after = shift(date, 1);
    const has = picked.beds.indexOf(bed) !== -1;
    const free = function (id) { return isFree(id, picked.start, after); };
    if (has && date >= picked.end && picked.beds.every(free)) {
      picked.end = after; // book longer
    } else if (has && date === picked.start && nights() === 1) {
      picked.beds = picked.beds.filter(function (id) { return id !== bed; });
    } else if (has && date >= picked.start && date < picked.end) {
      picked.end = date === picked.start ? after : date === shift(picked.end, -1) ? date : after; // book shorter
    } else if (!has && picked.beds.length && date >= picked.start && date < picked.end && isFree(bed, picked.start, picked.end)) {
      picked.beds.push(bed); // same nights, one more bed
    } else {
      picked = { beds: [bed], start: date, end: after };
    }
    sync();
  }

  function sync() {
    if (picked.beds.length) day = picked.start;
    if (map) {
      map.select(picked.beds);
      map.setParams({ start: day, end: picked.beds.length ? picked.end : shift(day, 1) });
    }
    draw();
  }

  function draw() {
    const end = picked.beds.length ? picked.end : null;
    all('[data-date]').forEach(function (node) {
      const date = node.dataset.date;
      const inRange = end && date >= picked.start && date < end;
      node.classList.toggle('is-day', date === day);
      node.classList.toggle('is-range', Boolean(inRange));
      if (node.classList.contains('sc-day')) node.setAttribute('aria-pressed', String(date === day));
    });
    all('.sc-bed').forEach(function (row) {
      const mine = picked.beds.indexOf(Number(row.dataset.bed)) !== -1;
      row.querySelectorAll('.sc-cell.is-free').forEach(function (cell) {
        const on = mine && cell.dataset.date >= picked.start && cell.dataset.date < end;
        cell.classList.toggle('is-picked', on);
        cell.setAttribute('aria-pressed', String(on));
      });
    });
    const quick = $('scQuick');
    placePanel();
    if (!picked.beds.length) quick.hidden = true;
    else if (wide.matches) quick.hidden = guestBeside();
    showBar();
    all('#scQuick .ui-btn.primary').forEach(function (button) { button.disabled = !picked.beds.length || picked.start < today; });
    page.classList.toggle('has-picks', picked.beds.length > 0);
    if (picked.beds.length) {
      const past = picked.start < today;
      const names = picked.beds.map(function (id) { const row = page.querySelector('.sc-bed[data-bed="' + id + '"]'); return row ? row.dataset.name : ''; }).filter(Boolean);
      $('scBookBeds').textContent = names.length && names.length < 3 ? names.join(', ') : plural(picked.beds.length, 'bed');
      $('scBookDates').textContent = past ? 'This day is in the past' : show(picked.start) + ' to ' + show(picked.end) + ' · ' + plural(nights(), 'night');
      $('scBookGo').hidden = $('scLockGo').hidden = past;
      const long = { weekday: 'short', day: 'numeric', month: 'short' };
      $('scQuickIn').textContent = show(picked.start, long);
      $('scQuickOut').textContent = show(picked.end, long);
      $('scQuickNights').textContent = past ? 'This day is in the past' : plural(nights(), 'night') + ' · ' + plural(picked.beds.length, 'bed');
      $('scQuickBeds').textContent = names.length > 6 ? names.slice(0, 5).join(', ') + ' and ' + (names.length - 5) + ' more' : names.join(', ');
      $('scQuickFull').dataset.url = page.dataset.book + '?' + new URLSearchParams({ beds: picked.beds.join(','), check_in: picked.start, checkout: picked.end });
    }
    if (drag) return; // nothing above the calendar may move while dragging
    const box = $('scScroll');
    const top = box && box.getBoundingClientRect().top;
    agenda();
    if (box && top < window.innerHeight) window.scrollBy(0, box.getBoundingClientRect().top - top);
  }

  /* ── One guest or lock ── */
  let opened = null;
  // Beside the calendar when opened from it, otherwise a pop-up.
  function guestBeside() { return $('scGuest').open && !$('scGuest').matches(':modal'); }
  function hideGuest() {
    if (pending) { pending.ghost.remove(); pending.bar.classList.remove('is-moving'); pending = null; }
    $('scMove').hidden = true;
    if ($('scGuest').open) $('scGuest').close();
  }
  function openGuest(item, beside) {
    const dialog = $('scGuest');
    hideGuest();
    const isLock = item.type === 'lock';
    opened = item;
    $('scGuestName').textContent = item.guest;
    $('scGuestLabel').textContent = item.label;
    const facts = $('scGuestFacts');
    facts.replaceChildren();
    [
      ['Phone', item.phone],
      ['Dates', item.when + (item.nights > 0 ? ' · ' + plural(item.nights, 'night') : '')],
      ['Beds', item.beds.join(', ')], ['Guests', item.guests ? String(item.guests) : ''], ['Locked by', item.by],
      ['Booked through', item.source], ['Price', item.price], ['Payment', item.payment],
    ].forEach(function (fact) {
      if (!fact[1]) return;
      const value = el('dd');
      if (fact[0] === 'Phone') {
        const call = el('a', '', fact[1]);
        call.href = 'tel:' + fact[1].replace(/[^+\d]/g, '');
        value.append(call);
      } else value.textContent = fact[1];
      facts.append(el('dt', '', fact[0]), value);
    });
    const canCheckIn = item.checkin_url && item.start <= today;
    $('scGuestCheckin').hidden = !canCheckIn;
    if (canCheckIn) $('scGuestCheckin').action = item.checkin_url;
    $('scGuestError').hidden = true;
    $('scUnlock').hidden = !isLock;
    $('scGuestOpen').hidden = isLock;
    const change = $('scChange');
    change.hidden = !item.move_url;
    $('scChangeStart').hidden = item.type === 'stay'; // a guest who is here can only stay longer
    $('scChangeEnd').textContent = isLock ? 'Free again on' : 'Checkout';
    change.start.value = item.start;
    change.end.value = item.checkout;
    change.end.min = item.type === 'stay' ? item.checkout : shift(item.start, 1);
    $('scGuestChat').hidden = !item.whatsapp;
    if (item.whatsapp) $('scGuestChat').href = item.whatsapp;
    $('scGuestOpen').href = item.url;
    $('scGuestOpen').textContent = item.checkin_url ? 'Change beds' : item.kind === 'overdue' ? 'Check out or extend' : 'Open stay';
    if ($('scGuestShow')) {
      $('scGuestShow').hidden = item.kind === 'left' || !map || !item.bed_ids.length;
      $('scGuestShow').onclick = function () {
        dialog.close();
        const first = page.querySelector('.sc-day').dataset.date;
        chooseDay(item.kind === 'overdue' ? today : item.start > first ? item.start : day < item.end && day >= item.start ? day : first);
        map.showBed(item.bed_ids[0]);
        $('scBuilding').scrollIntoView({ block: 'center', behavior: 'smooth' });
      };
    }
    if (!beside) { dialog.showModal(); return; }
    // While dragging, only show it: show() would also move the focus.
    if (drag) dialog.setAttribute('open', ''); else dialog.show();
    picked = { beds: [], start: null, end: null };
    draw();
  }
  $('scGuest').addEventListener('click', function (event) {
    if (event.target.closest('[data-close]') || event.target === this && this.matches(':modal')) hideGuest();
  });
  $('scGuest').addEventListener('close', function () { if (!drag) draw(); });

  /* ── Sending changes ── */
  function send(url, data) {
    return fetch(url, { method: 'POST', headers: { 'X-CSRFToken': page.dataset.csrf, 'X-Requested-With': 'fetch' }, body: new URLSearchParams(data) })
      .then(function (response) { return response.json(); })
      .then(function (answer) {
        if (!answer.ok) throw new Error(answer.error);
        picked = { beds: [], start: null, end: null };
        return refresh().then(function () { tell(answer.message); });
      })
      .catch(function (error) {
        throw error instanceof TypeError || error instanceof SyntaxError ? new Error('That did not work. Check your connection and try again.') : error;
      });
  }
  // Read the page again and swap in what changed, so nothing jumps.
  function refresh() {
    return fetch(window.location.href).then(function (response) { return response.text(); }).then(function (html) {
      const fresh = new DOMParser().parseFromString(html, 'text/html');
      const closed = all('.sc-room.is-closed').map(function (room) { return room.dataset.room; });
      const kinds = all('.sc-kind[aria-pressed="true"]').map(function (button) { return button.dataset.kind; });
      if (!fresh.getElementById('scItems')) { window.location.reload(); return; }
      items = JSON.parse(fresh.getElementById('scItems').textContent);
      ['scDays', 'scNeeds', 'scKinds', 'scGrid'].forEach(function (id) {
        if ($(id) && fresh.getElementById(id)) $(id).innerHTML = fresh.getElementById(id).innerHTML;
      });
      closed.forEach(function (id) {
        const room = page.querySelector('.sc-room[data-room="' + id + '"]');
        if (!room) return;
        room.classList.add('is-closed');
        room.querySelector('button.sc-name').setAttribute('aria-expanded', 'false');
      });
      all('.sc-kind').forEach(function (button) { button.setAttribute('aria-pressed', String(kinds.indexOf(button.dataset.kind) !== -1)); });
      if (window.lucide) window.lucide.createIcons();
      oneTabStop();
      filter();
      if (map) { map.select([]); map.setParams({ start: day, end: shift(day, 1) }); }
      draw();
    });
  }
  function beds(ids) { return ids.map(function (id) { return ['beds', id]; }); }
  let telling = null;
  function tell(message, bad) {
    const note = $('scNote');
    note.textContent = message;
    note.classList.toggle('is-bad', Boolean(bad));
    note.classList.add('is-on');
    clearTimeout(telling);
    telling = setTimeout(function () { note.classList.remove('is-on'); }, bad ? 7000 : 3500);
  }

  $('scUnlock').addEventListener('click', function () {
    send(opened.remove_url, []).then(hideGuest, guestError);
  });
  $('scChange').addEventListener('submit', function (event) {
    event.preventDefault();
    send(opened.move_url, beds(opened.bed_ids).concat([['start', this.start.value], ['end', this.end.value]]))
      .then(hideGuest, guestError);
  });
  function guestError(error) { $('scGuestError').textContent = error.message; $('scGuestError').hidden = false; }

  /* ── Quick panel: book or lock what is picked ── */
  function openQuick(mode) {
    hideGuest();
    $('scQuick').hidden = false;
    setMode(mode);
    draw();
  }
  function currentMode() { return $('scQuickLock').hidden ? 'book' : 'lock'; }
  function setMode(mode) {
    all('.sc-modes button').forEach(function (button) { button.setAttribute('aria-pressed', String(button.dataset.mode === mode)); });
    $('scQuickTitle').textContent = mode === 'book' ? 'New booking' : 'Lock beds';
    $('scQuickBook').hidden = mode !== 'book';
    $('scQuickLock').hidden = mode !== 'lock';
    $('scQuickError').hidden = true;
    // On a phone the keyboard would cover the choice, so wait for a touch.
    if (window.matchMedia('(hover: hover)').matches) (mode === 'book' ? $('scQuickBook').elements.name : $('scQuickLock').elements.reason).focus({ preventScroll: true });
  }
  function submitQuick(url) {
    return function (event) {
      event.preventDefault();
      const form = this;
      const button = form.querySelector('.ui-btn.primary');
      button.disabled = true;
      $('scQuickError').hidden = true;
      send(url, Array.from(new FormData(form)).concat(beds(picked.beds), [['start', picked.start], ['end', picked.end]]))
        .then(function () { form.reset(); markReason(); }, function (error) {
          $('scQuickError').textContent = error.message;
          $('scQuickError').hidden = false;
        }).finally(draw);
    };
  }
  function markReason() {
    const reason = $('scQuickLock').elements.reason.value;
    all('.sc-reasons button').forEach(function (button) { button.setAttribute('aria-pressed', String(button.textContent === reason)); });
  }
  $('scQuickBook').addEventListener('submit', submitQuick(page.dataset.quick));
  $('scQuickLock').addEventListener('submit', submitQuick(page.dataset.lock));
  $('scQuickLock').addEventListener('input', markReason);
  $('scBookGo').addEventListener('click', function () { openQuick('book'); });
  $('scLockGo').addEventListener('click', function () { openQuick('lock'); });
  $('scQuickClose').addEventListener('click', function () { chooseDay(day); });
  $('scQuick').addEventListener('click', function (event) {
    const mode = event.target.closest('[data-mode]');
    const reason = event.target.closest('.sc-reasons button');
    if (mode) setMode(mode.dataset.mode);
    if (reason) { $('scQuickLock').elements.reason.value = reason.textContent; markReason(); }
  });
  /* ── Full booking form, in an overlay (booking-form.js) ── */
  function openFull(url, values) {
    BookingForm.open(url, { values: values, onDone: function (message) {
      $('scQuickBook').reset();
      picked = { beds: [], start: null, end: null };
      refresh().then(function () { tell(message); });
    } });
  }
  $('scQuickFull').addEventListener('click', function () {
    const values = Object.fromEntries(new FormData($('scQuickBook')));
    openFull(this.dataset.url, values);
  });
  $('scNew').addEventListener('click', function (event) {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    openFull(this.href, null);
  });

  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || BookingForm.isOpen()) return;
    if (drag) { stopDrag(); hideGuest(); draw(); }
    else if (guestBeside()) hideGuest();
    else if (picked.beds.length) chooseDay(day);
  });

  /* ── Dragging: free nights to pick them, a bar to move it, its end to
        stretch it. A mouse drags at once; a finger holds first, so an
        ordinary swipe still scrolls. ── */
  const HOLD_MS = 320;
  let dragged = false; // swallow the click that follows a drag
  const scroller = $('scScroll');

  function rowAt(y) {
    return all('.sc-bed').find(function (row) { const box = row.getBoundingClientRect(); return box.height && y >= box.top && y < box.bottom; });
  }
  function dates() { return all('.sc-head').map(function (head) { return head.dataset.date; }); }
  function columnAt(x) {
    const track = page.querySelector('.sc-heads .sc-track').getBoundingClientRect();
    return (x - track.left) / (track.width / drag.dates.length);
  }

  function startDrag(target, x, y) {
    const bar = target.closest('.sc-bar');
    const cell = target.closest('.sc-cell.is-free');
    if (bar) {
      const item = items.find(function (entry) { return entry.key === bar.dataset.key; });
      if (!item || !item.move_url) return null;
      const box = bar.getBoundingClientRect();
      const grip = bar.querySelector('.sc-grip');
      const reach = Math.min(gripWidth(), box.width / 2);
      return { mode: grip && x > box.right - reach ? 'stretch' : 'move', item: item, bar: bar, bed: Number(bar.closest('.sc-bed').dataset.bed) };
    }
    return cell ? { mode: 'pick', row: cell.closest('.sc-bed'), date: cell.dataset.date } : null;
  }
  function gripWidth() { return window.matchMedia('(pointer: coarse)').matches ? 30 : 12; }

  function beginDrag(x, y) {
    drag.on = true;
    drag.dates = dates();
    drag.from = columnAt(x);
    page.classList.add('is-dragging');
    hideGuest();
    if (drag.mode === 'pick') {
      $('scQuick').hidden = false;
    } else {
      openGuest(drag.item, true);
      drag.ghost = el('div', 'sc-ghost');
      drag.bar.classList.add('is-moving');
    }
    dragTo(x, y);
    drag.timer = setInterval(edgeScroll, 30);
  }

  function dragTo(x, y) {
    drag.x = x;
    drag.y = y;
    const column = columnAt(x);
    const last = drag.dates.length - 1;
    const date = drag.dates[Math.max(0, Math.min(last, Math.floor(column)))];
    const row = rowAt(y);
    if (drag.mode === 'pick') { pickTo(row || drag.over || drag.row, date); return; }
    const item = drag.item;
    const next = { bed: drag.bed, start: item.start, end: item.checkout };
    if (drag.mode === 'stretch') {
      const least = item.type === 'stay' ? item.checkout : shift(item.start, 1);
      next.end = date > least ? date : least;
    } else {
      if (row) next.bed = Number(row.dataset.bed);
      // A guest who is here changes bed today; only bookings and locks change days.
      const by = item.type === 'stay' ? 0 : Math.round(column - drag.from);
      next.start = shift(item.start, by);
      next.end = shift(item.checkout, by);
      if (by && next.start < today) { next.end = shift(next.end, Math.round((new Date(today) - new Date(next.start)) / 864e5)); next.start = today; }
    }
    drag.next = next;
    drag.changed = next.bed !== drag.bed || next.start !== item.start || next.end !== item.checkout;
    const seenEnd = item.kind === 'overdue' && next.end < item.end ? item.end : next.end;
    drag.ok = (item.bed_ids.indexOf(next.bed) === -1 || next.bed === drag.bed) && cellsOf(next.bed).every(function (cell) {
      const day = cell.dataset.date;
      return day < today || day < next.start || day >= seenEnd || cell.classList.contains('is-free') || next.bed === drag.bed && day >= item.start && day < item.end;
    });
    const width = 100 / drag.dates.length;
    const gap = function (iso) { return Math.round((new Date(iso) - new Date(drag.dates[0])) / 864e5) + 0.5; };
    const left = Math.max(0, gap(next.start));
    const right = Math.min(drag.dates.length, gap(seenEnd));
    drag.ghost.style.left = left * width + '%';
    drag.ghost.style.width = Math.max(0, right - left) * width + '%';
    drag.ghost.classList.toggle('is-bad', !drag.ok);
    drag.ghost.textContent = (drag.ok ? '' : 'Not free · ') + (drag.mode === 'stretch' ? 'until ' + show(next.end) : show(next.start) + ' to ' + show(next.end));
    const target = page.querySelector('.sc-bed[data-bed="' + next.bed + '"]');
    target.querySelector('.sc-track').append(drag.ghost);
    const others = item.bed_ids.length - 1;
    $('scMove').hidden = false;
    $('scMove').classList.toggle('is-bad', !drag.ok);
    $('scMoveLabel').textContent = !drag.changed ? 'Drag to a new place' : drag.ok ? (drag.mode === 'stretch' ? 'New dates' : 'Move to') : 'Not free here';
    $('scMoveBeds').textContent = target.dataset.name + (others ? ' and ' + plural(others, 'more bed') : '');
    $('scMoveDates').textContent = show(next.start) + ' to ' + show(next.end) + ' · ' + plural(Math.round((new Date(next.end) - new Date(next.start)) / 864e5), 'night');
  }

  // The first bed decides which nights are possible; the others join if free.
  function pickTo(row, date) {
    drag.over = row;
    let start = date < drag.date ? date : drag.date;
    let end = shift(date < drag.date ? drag.date : date, 1);
    const own = Number(drag.row.dataset.bed);
    while (start < drag.date && !isFree(own, start, shift(drag.date, 1))) start = shift(start, 1);
    while (end > shift(drag.date, 1) && !isFree(own, drag.date, end)) end = shift(end, -1);
    const rows = all('.sc-room:not(.is-closed) .sc-bed');
    const range = [rows.indexOf(drag.row), rows.indexOf(row)].sort(function (a, b) { return a - b; });
    picked = { beds: rows.slice(range[0], range[1] + 1).map(function (r) { return Number(r.dataset.bed); }).filter(function (id) { return isFree(id, start, end); }), start: start, end: end };
    day = start;
    draw();
  }

  function edgeScroll() {
    const box = scroller.getBoundingClientRect();
    const name = page.querySelector('.sc-heads .sc-name').offsetWidth;
    const near = function (value, low, high) { return value < low + 34 ? -9 : value > high - 34 ? 9 : 0; };
    const x = near(drag.x, box.left + name, Math.min(box.right, window.innerWidth));
    const y = near(drag.y, Math.max(box.top + 48, 0), Math.min(box.bottom, wide.matches ? window.innerHeight : $('scSide').getBoundingClientRect().top || window.innerHeight));
    if (!x && !y) return;
    const before = scroller.scrollLeft + scroller.scrollTop;
    scroller.scrollBy(x, y);
    if (scroller.scrollLeft + scroller.scrollTop !== before) dragTo(drag.x, drag.y);
  }

  function stopDrag(keep) {
    const was = drag;
    drag = null;
    if (!was) return null;
    clearTimeout(was.hold);
    clearInterval(was.timer);
    page.classList.remove('is-dragging');
    if (was.ghost && !keep) { was.ghost.remove(); was.bar.classList.remove('is-moving'); }
    return was;
  }

  // The new place stays drawn, with Save in the side panel, until it is decided.
  function dropBar(was) {
    pending = was;
    if (was.changed && was.ok) return;
    hideGuest();
    if (was.changed) tell('That bed is not free on those nights.', true);
  }
  $('scMoveCancel').addEventListener('click', hideGuest);
  $('scMoveSave').addEventListener('click', function () {
    const button = this;
    const was = pending;
    const ids = was.item.bed_ids.map(function (id) { return id === was.bed ? was.next.bed : id; });
    button.disabled = true;
    $('scGuestError').hidden = true;
    send(was.item.move_url, beds(ids).concat([['start', was.next.start], ['end', was.next.end]]))
      .then(hideGuest, guestError).finally(function () { button.disabled = false; });
  });

  if (scroller) {
    scroller.addEventListener('pointerdown', function (event) {
      dragged = false;
      if (drag || event.button !== 0 || !event.isPrimary) return;
      const x = event.clientX;
      const y = event.clientY;
      drag = startDrag(event.target, x, y);
      if (!drag) return;
      drag.pointer = event.pointerId;
      drag.x0 = x;
      drag.y0 = y;
      if (event.pointerType !== 'mouse') {
        drag.touch = true;
        drag.hold = setTimeout(function () {
          beginDrag(x, y);
          if (navigator.vibrate) navigator.vibrate(15);
        }, HOLD_MS);
      }
    });
    window.addEventListener('pointermove', function (event) {
      if (!drag || event.pointerId !== drag.pointer) return;
      if (drag.on) { dragTo(event.clientX, event.clientY); return; }
      const far = Math.hypot(event.clientX - drag.x0, event.clientY - drag.y0);
      if (drag.touch) { if (far > 10) stopDrag(); } else if (far > 5) beginDrag(drag.x0, drag.y0), dragTo(event.clientX, event.clientY);
    });
    window.addEventListener('pointerup', function (event) {
      if (!drag || event.pointerId !== drag.pointer) return;
      const was = stopDrag(true);
      if (!was.on) return;
      dragged = true;
      setTimeout(function () { dragged = false; }, 50);
      if (was.mode !== 'pick') { dropBar(was); return; }
      sync();
      openQuick(currentMode());
    });
    window.addEventListener('pointercancel', function (event) { if (!drag || event.pointerId !== drag.pointer) return; const was = stopDrag(); if (was.on) { hideGuest(); draw(); } });
    // Once the hold has started a drag, the finger must not scroll the page.
    scroller.addEventListener('touchmove', function (event) { if (drag && drag.on) event.preventDefault(); }, { passive: false });
    scroller.addEventListener('contextmenu', function (event) { if (drag && drag.touch) event.preventDefault(); });
    scroller.addEventListener('dragstart', function (event) { event.preventDefault(); });
    page.addEventListener('click', function (event) {
      if (dragged) { event.preventDefault(); event.stopPropagation(); dragged = false; }
    }, true);
  }

  /* ── Search and filters ── */
  function filter() {
    const query = $('scSearch').value.trim().toLowerCase();
    const kinds = all('.sc-kind[aria-pressed="true"]').map(function (button) { return button.dataset.kind; });
    const active = query || kinds.length;
    const match = items.filter(function (item) {
      return (!query || item.guest.toLowerCase().indexOf(query) !== -1 || (item.phone || '').indexOf(query) !== -1) && (!kinds.length || kinds.indexOf(item.kind) !== -1);
    }).map(function (item) { return item.key; });
    const bars = all('.sc-bar');
    bars.forEach(function (bar) { bar.classList.toggle('is-dim', Boolean(active) && match.indexOf(bar.dataset.key) === -1); });
    $('scFound').textContent = active ? (match.length ? plural(match.length, 'guest') + ' found' : 'No guest found in these dates') : '';
    const first = active && bars.find(function (bar) { return !bar.classList.contains('is-dim'); });
    if (first) {
      const box = $('scScroll');
      const row = first.closest('.sc-row').getBoundingClientRect();
      const frame = box.getBoundingClientRect();
      if (row.top < frame.top + 60 || row.bottom > frame.bottom) box.scrollTop += row.top - frame.top - 80;
    }
  }
  $('scSearch').addEventListener('input', filter);
  $('scKinds').addEventListener('click', function (event) {
    const button = event.target.closest('.sc-kind');
    if (!button) return;
    button.setAttribute('aria-pressed', String(button.getAttribute('aria-pressed') !== 'true'));
    filter();
  });

  /* ── Wiring ── */
  page.querySelector('.sc-nav form').addEventListener('change', function (event) {
    // A half-typed year also fires "change"; wait for a real one.
    if (this.start_date.value > '2000' && !(event.target.type === 'date' && this.start_date.value.startsWith('0'))) this.requestSubmit();
  });
  $('scBookClear').addEventListener('click', function () { chooseDay(day); });
  page.addEventListener('click', function (event) {
    const dated = event.target.closest('.sc-day, .sc-head');
    if (dated) { chooseDay(dated.dataset.date); return; }
    const bar = event.target.closest('.sc-bar');
    if (bar && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
      event.preventDefault();
      openGuest(items.find(function (item) { return item.key === bar.dataset.key; }), true);
      return;
    }
    const cell = event.target.closest('.sc-cell.is-free');
    if (cell) { hideGuest(); pickNight(Number(cell.closest('.sc-bed').dataset.bed), cell.dataset.date); return; }
    const head = event.target.closest('button.sc-name');
    if (head) {
      const open = head.getAttribute('aria-expanded') !== 'true';
      head.setAttribute('aria-expanded', String(open));
      head.closest('.sc-room').classList.toggle('is-closed', !open);
    }
  });

  // One tab stop for all the nights; the arrow keys move between them.
  function oneTabStop() {
    const first = page.querySelector('.sc-cell.is-free');
    if (first) first.tabIndex = 0;
  }
  oneTabStop();
  const grid = page.querySelector('.sc-grid');
  if (grid) {
    grid.addEventListener('focusin', function (event) {
      if (!event.target.matches('.sc-cell')) return;
      grid.querySelectorAll('.sc-cell[tabindex="0"]').forEach(function (cell) { cell.tabIndex = -1; });
      event.target.tabIndex = 0;
    });
    grid.addEventListener('keydown', function (event) {
      const cell = event.target.closest('.sc-cell');
      const step = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] }[event.key];
      if (!cell || !step) return;
      event.preventDefault();
      const rows = all('.sc-room:not(.is-closed) .sc-bed').map(function (row) { return Array.from(row.querySelectorAll('.sc-cell')); });
      let r = rows.findIndex(function (row) { return row.indexOf(cell) !== -1; });
      let c = rows[r].indexOf(cell);
      do { r += step[0]; c += step[1]; } while (rows[r] && rows[r][c] && !rows[r][c].classList.contains('is-free'));
      if (rows[r] && rows[r][c]) rows[r][c].focus();
    });
  }

  if ($('scBuilding')) {
    map = RoomMap.mount($('scBuilding'), {
      url: page.dataset.map,
      params: { start: day, end: shift(day, 1) },
      onChange: function (ids) {
        if (!ids.length && !picked.beds.length) return;
        picked = ids.length ? { beds: ids, start: picked.start || day, end: picked.end || shift(day, 1) } : { beds: [], start: null, end: null };
        draw();
      },
      onTaken: function (bed) {
        const item = items.find(function (entry) { return bed.lock_id ? entry.key === 'l' + bed.lock_id : bed.url && entry.url === bed.url; });
        if (item) openGuest(item);
        return Boolean(item);
      },
    });
  }
  draw();
  const chosen = page.querySelector('.sc-day.is-day');
  if (chosen) $('scDays').scrollLeft = chosen.offsetLeft - $('scDays').offsetLeft - 12;
}());
