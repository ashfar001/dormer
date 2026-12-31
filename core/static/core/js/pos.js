/* Guest POS: tap or scan products, choose how it is paid, done.

   The sale on the right goes through three steps in the same place (cart, pay,
   done), so nothing opens on top and the page never reloads between sales.
   A USB or Bluetooth scanner types very fast and ends with Enter; that is
   caught anywhere on the page, whatever field the cursor is in. */
(function () {
  'use strict';
  const till = document.getElementById('till');
  if (!till) return;
  const $ = function (id) { return document.getElementById(id); };
  const url = till.dataset;
  const SAVED = 'pos.sale.' + url.property;
  const METHODS = { cash: 'Cash', upi: 'UPI', card: 'Card' };

  const products = new Map();
  $('tillGrid').querySelectorAll('.till-item').forEach(function (tile) {
    const d = tile.dataset;
    products.set(Number(d.id), {
      id: Number(d.id), name: d.name, sku: d.sku, barcode: d.barcode, category: d.category, unit: d.unit,
      price: cents(d.price), stock: Number(d.stock), low: Number(d.low), tile: tile,
    });
  });

  let cart = new Map(); // product id -> quantity, in the order added
  let guest = null;
  let bill = null; // the chosen guest's open bill
  let bills = readJson('tillInitialBills') || [];
  let step = 'cart';
  let method = '';
  let busy = false;
  let billLoading = false;
  let asking = null; // the button waiting for its second tap: { button, label, since, timer }
  let stopCamera = null;
  let cameraWanted = false;

  // ── Helpers ── (money is counted in paise, so sums are exact)
  function cents(value) { return Math.round(Number(value) * 100) || 0; }
  function money(value) {
    return '₹' + (value / 100).toLocaleString('en-IN', { minimumFractionDigits: value % 100 ? 2 : 0, maximumFractionDigits: 2 });
  }
  function plain(value) { return (value / 100).toFixed(2); }
  function readJson(id) { return JSON.parse($(id).textContent || 'null'); }
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }
  function icon(name) { const i = el('i'); i.dataset.lucide = name; return i; }
  function drawIcons() { if (window.lucide) window.lucide.createIcons(); }
  function amount(n) { return String(Math.round(n * 100) / 100); }
  function say(box, text) { box.replaceChildren(); if (text) box.append(text); box.hidden = !text; }
  function getJson(address) {
    return fetch(address, { headers: { Accept: 'application/json' } }).then(function (response) {
      if (!response.ok) throw new Error(response.status);
      return response.json();
    });
  }

  let sound = null;
  function beep(good) {
    if (navigator.vibrate) navigator.vibrate(good ? 40 : [80, 60, 80]);
    try {
      sound = sound || new (window.AudioContext || window.webkitAudioContext)();
      sound.resume();
      const tone = sound.createOscillator(), volume = sound.createGain();
      tone.frequency.value = good ? 1250 : 240;
      volume.gain.setValueAtTime(0.12, sound.currentTime);
      volume.gain.exponentialRampToValueAtTime(0.001, sound.currentTime + (good ? 0.12 : 0.35));
      tone.connect(volume).connect(sound.destination);
      tone.start();
      tone.stop(sound.currentTime + 0.36);
    } catch (error) { /* no sound on this device */ }
  }

  // ── Totals ──
  function sums() {
    let items = 0, count = 0;
    cart.forEach(function (qty, id) { items += Math.round(products.get(id).price * qty); count += qty; });
    const withBill = bill && $('tillInclude').checked;
    // An open bill's own discount is replaced when it is paid, as on the server.
    const before = items + (withBill ? cents(bill.subtotal) : 0);
    const percent = Math.min(Math.max(Number($('tillDiscount').value) || 0, 0), 100);
    const discount = Math.round(before * percent / 100);
    return { items: items, count: count, withBill: Boolean(withBill), discount: discount, due: before - discount };
  }

  // ── Drawing ──
  function showStep(name) {
    stopAsking();
    step = name;
    till.querySelectorAll('[data-step]').forEach(function (part) { part.hidden = part.dataset.step !== name; });
    if (name !== 'pay') { $('tillUpiMethod').value = ''; changed($('tillUpiMethod')); }
  }
  function changed(field) { field.dispatchEvent(new Event('change', { bubbles: true })); }
  function openTicket(open) { document.documentElement.classList.toggle('till-ticket-open', open); }

  function drawTile(product) {
    const qty = cart.get(product.id) || 0;
    const left = product.stock - qty;
    const tile = product.tile;
    tile.classList.toggle('is-chosen', qty > 0);
    tile.classList.toggle('is-out', product.stock <= 0);
    tile.disabled = product.stock <= 0;
    const badge = tile.querySelector('.till-qty');
    badge.hidden = !qty;
    badge.textContent = amount(qty);
    const stock = tile.querySelector('.till-stock');
    stock.textContent = product.stock <= 0 ? 'Out of stock' : amount(left) + ' left';
    stock.classList.toggle('is-low', product.stock > 0 && product.stock <= product.low);
  }

  function drawLines() {
    const box = $('tillLines');
    const focused = document.activeElement && box.contains(document.activeElement) ? document.activeElement.dataset : null;
    const kept = focused && { id: focused.id, act: focused.act };
    box.replaceChildren();
    if (!cart.size) {
      const empty = el('div', 'ui-empty');
      empty.append(icon('scan-barcode'), el('strong', '', bill ? 'Nothing new added' : 'Nothing added yet'),
        el('p', '', bill ? 'Add products, or take the payment for the bill below.' : 'Tap a product or scan its barcode.'));
      box.append(empty);
    }
    cart.forEach(function (qty, id) {
      const product = products.get(id);
      const line = el('div', 'till-line');
      const text = el('span', 'till-line-name');
      text.append(el('b', '', product.name), el('small', '', money(product.price) + ' each'));
      const steps = el('span', 'till-steps');
      const less = el('button', '', '−'), more = el('button', '', '+'), field = el('input');
      [[less, 'less', 'One less ' + product.name], [more, 'more', 'One more ' + product.name], [field, 'set', 'Quantity of ' + product.name]].forEach(function (part) {
        part[0].dataset.id = id; part[0].dataset.act = part[1]; part[0].setAttribute('aria-label', part[2]);
      });
      less.type = more.type = 'button';
      Object.assign(field, { type: 'number', min: 0, step: 'any', inputMode: 'decimal', value: amount(qty) });
      steps.append(less, field, more);
      const remove = el('button', 'till-remove');
      remove.type = 'button'; remove.dataset.id = id; remove.dataset.act = 'remove'; remove.setAttribute('aria-label', 'Remove ' + product.name);
      remove.append(icon('trash-2'));
      line.append(text, el('b', 'till-line-sum', money(Math.round(product.price * qty))), steps, remove);
      box.append(line);
    });
    if (kept) { const again = box.querySelector('[data-id="' + kept.id + '"][data-act="' + kept.act + '"]'); if (again) again.focus(); }
  }

  function drawGuest() {
    $('tillGuestFind').hidden = Boolean(guest);
    const box = $('tillGuest');
    box.hidden = !guest;
    box.replaceChildren();
    if (!guest) return;
    const text = el('span');
    text.append(el('b', '', guest.name), el('small', '', guest.active_stay ? (guest.room || 'Checked in') : 'Not checked in, so they pay now'));
    const clear = el('button', 'ui-icon-btn');
    clear.type = 'button'; clear.setAttribute('aria-label', 'Remove guest'); clear.append(icon('x'));
    clear.addEventListener('click', function () { chooseGuest(null); });
    box.append(el('span', 'ui-avatar', guest.name.slice(0, 1).toUpperCase()), text, clear);
  }

  function drawBill() {
    $('tillOpenBill').hidden = !bill;
    if (!bill) return;
    $('tillOpenTotal').textContent = money(cents(bill.total));
    const box = $('tillOpenLines');
    box.replaceChildren();
    bill.rounds.forEach(function (round) {
      box.append(el('small', '', new Date(round.time).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })));
      round.items.forEach(function (item) {
        const line = el('p');
        line.append(el('span', '', amount(Number(item.quantity)) + ' × ' + item.name), el('span', '', money(cents(item.total))));
        box.append(line);
      });
    });
  }

  function drawTotals() {
    stopAsking(); // the amount may be another one now
    const t = sums();
    const canBill = Boolean(guest && guest.active_stay);
    $('tillClear').hidden = !cart.size;
    $('tillIncludeWrap').hidden = !bill;
    if (bill) $('tillIncludeWrap').querySelector('span').textContent = (cart.size ? 'Also pay the open bill (' : 'Pay the open bill (') + money(cents(bill.subtotal)) + ')';
    $('tillDiscountRow').hidden = !t.discount;
    $('tillDiscountAmount').textContent = '−' + money(t.discount);
    $('tillTotal').textContent = money(t.due);
    const toBill = $('tillToBill');
    toBill.hidden = !(canBill && cart.size);
    toBill.textContent = 'Add ' + money(t.items) + ' to ' + (guest ? guest.name.split(' ')[0] : '') + "'s bill";
    toBill.disabled = busy;
    $('tillOr').hidden = toBill.hidden;
    const payable = cart.size > 0 || t.withBill;
    $('tillPay').querySelectorAll('button').forEach(function (button) { button.disabled = !payable || busy || billLoading; });
    $('tillBar').hidden = !cart.size && !guest;
    $('tillBarCount').textContent = cart.size ? amount(t.count) + (t.count === 1 ? ' item' : ' items') : guest ? guest.name : '';
    $('tillBarTotal').textContent = money(t.due);
  }

  function draw() {
    products.forEach(drawTile);
    drawLines();
    drawGuest();
    drawBill();
    drawTotals();
    drawIcons();
    try {
      window.sessionStorage.setItem(SAVED, JSON.stringify({ cart: Array.from(cart), guest: guest }));
    } catch (error) { /* private window: the sale just isn't kept over a reload */ }
  }

  // ── The cart ──
  function setQty(id, qty) {
    const product = products.get(id);
    say($('tillCartError'), '');
    if (!(qty > 0)) cart.delete(id);
    else {
      if (qty > product.stock) {
        qty = product.stock;
        say($('tillCartError'), 'Only ' + amount(product.stock) + ' ' + product.unit + ' of ' + product.name + ' in stock.');
      }
      cart.set(id, Math.round(qty * 100) / 100);
    }
    draw();
  }

  /* Returns whether it went in, for the scanner's sound. */
  function add(product) {
    if (busy || step === 'pay') { warn('Finish or go back from this payment first, then add ' + product.name + '.'); return false; }
    if (step === 'done') newSale();
    const next = (cart.get(product.id) || 0) + 1;
    if (next > product.stock) {
      warn(product.stock > 0 ? 'Only ' + amount(product.stock) + ' ' + product.unit + ' of ' + product.name + ' in stock.' : product.name + ' is out of stock.');
      return false;
    }
    warn('');
    setQty(product.id, next);
    return true;
  }

  /* Shown above the products and in the open sale, whichever is on screen. */
  function warn(text) {
    say($('tillSay'), text);
    say(step === 'pay' ? $('tillPayError') : $('tillCartError'), text);
  }

  function newSale() {
    cart = new Map();
    guest = null;
    bill = null;
    $('tillDiscount').value = $('tillNote').value = $('tillGiven').value = '';
    $('tillInclude').checked = true;
    $('tillExtra').open = false;
    warn('');
    showStep('cart');
    draw();
    drawBills();
  }

  $('tillGrid').addEventListener('click', function (event) {
    const tile = event.target.closest('.till-item');
    if (tile) add(products.get(Number(tile.dataset.id)));
  });
  $('tillLines').addEventListener('click', function (event) {
    const button = event.target.closest('button[data-act]');
    if (!button || busy) return;
    const id = Number(button.dataset.id), qty = cart.get(id) || 0;
    setQty(id, button.dataset.act === 'more' ? qty + 1 : button.dataset.act === 'less' ? qty - 1 : 0);
  });
  $('tillLines').addEventListener('change', function (event) {
    if (event.target.dataset.act === 'set') setQty(Number(event.target.dataset.id), Number(event.target.value));
  });
  $('tillLines').addEventListener('focusin', function (event) { if (event.target.dataset.act === 'set') event.target.select(); });
  $('tillClear').addEventListener('click', function () { cart = new Map(); warn(''); draw(); });
  $('tillDiscount').addEventListener('input', drawTotals);
  $('tillInclude').addEventListener('change', drawTotals);
  $('tillBar').addEventListener('click', function () { openTicket(true); });
  till.querySelector('[data-ticket-close]').addEventListener('click', function () { openTicket(false); });

  // ── Finding products ──
  let category = '';
  function filter() {
    const words = $('tillSearch').value.trim().toLowerCase().split(/\s+/);
    const shown = [];
    products.forEach(function (product) {
      const text = [product.name, product.sku, product.barcode].join(' ').toLowerCase();
      const match = (!category || product.category === category) && words.every(function (word) { return text.indexOf(word) !== -1; });
      product.tile.hidden = !match;
      if (match) shown.push(product);
    });
    $('tillNone').hidden = shown.length > 0;
    return shown;
  }
  $('tillSearch').addEventListener('input', filter);
  $('tillSearch').addEventListener('keydown', function (event) {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    const text = this.value.trim();
    if (!text) return;
    // Enter adds an exact barcode or SKU, or the only product left on screen.
    const found = byCode(text) || (filter().length === 1 && filter()[0]);
    if (found) { beep(add(found)); this.value = ''; filter(); }
    else if (/^\d{8,14}$/.test(text)) { this.value = ''; filter(); scanned(text); }
  });
  if ($('tillCats')) $('tillCats').addEventListener('click', function (event) {
    const button = event.target.closest('button');
    if (!button) return;
    this.querySelectorAll('button').forEach(function (other) { other.setAttribute('aria-pressed', other === button); });
    category = button.dataset.category;
    filter();
  });

  // ── Barcodes ──
  function sameCode(code) { return /^0\d{12}$/.test(code) ? code.slice(1) : code.toLowerCase(); } // UPC is EAN without its 0
  function byCode(code) {
    const wanted = sameCode(code);
    const all = Array.from(products.values());
    return all.find(function (p) { return p.barcode && sameCode(p.barcode) === wanted; })
      || all.find(function (p) { return p.sku && p.sku.toLowerCase() === code.toLowerCase(); });
  }
  function scanned(code) {
    code = code.trim();
    const product = byCode(code);
    if (product) {
      const added = add(product);
      beep(added);
      return Promise.resolve(added ? product.name + ' added' : product.name + ' not added');
    }
    beep(false);
    return getJson(url.barcodeUrl + '?barcode=' + encodeURIComponent(code)).then(function (data) {
      if (data.found) { // put on sale after this page was opened
        warn(data.product.name + ' is new. Reload the page to sell it; this sale is kept.');
        return data.product.name + ' is new: reload the page';
      }
      warn('No product has the barcode ' + code + '. ');
      if (url.addUrl && step !== 'pay') {
        [$('tillSay'), $('tillCartError')].forEach(function (box) {
          const link = el('a', '', 'Add it to the shop');
          link.href = url.addUrl + '?' + new URLSearchParams({ barcode: code });
          box.append(link);
        });
      }
      return 'Not in the shop: ' + code;
    }).catch(function () {
      warn('Barcode ' + code + ' could not be checked. Look at your connection.');
      return 'Could not check ' + code;
    });
  }

  let burst = null; // keys that may be coming from a scanner
  document.addEventListener('keydown', function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
    const now = event.timeStamp;
    if (burst && now - burst.last > 100) burst = null;
    if (event.key.length === 1) {
      if (!burst) {
        const field = document.activeElement;
        const typing = field && /^(INPUT|TEXTAREA)$/.test(field.tagName) && !/^(checkbox|radio)$/.test(field.type);
        burst = { text: '', first: now, last: now, field: typing ? field : null, value: typing ? field.value : '' };
      }
      burst.text += event.key;
      burst.last = now;
      return;
    }
    if (event.key === 'Shift' || (event.key !== 'Enter' && event.key !== 'Tab')) return;
    const read = burst;
    burst = null;
    // Nobody types like this: under 45 ms from one key to the next.
    if (!read || read.text.length < 4 || (read.last - read.first) / (read.text.length - 1) > 45) return;
    event.preventDefault();
    event.stopPropagation();
    if (read.field) { // take the code out of the field it was typed into
      read.field.value = read.value;
      read.field.dispatchEvent(new Event('input', { bubbles: true }));
    }
    scanned(read.text);
  }, true);

  function closeCamera() {
    cameraWanted = false;
    if (stopCamera) stopCamera();
    stopCamera = null;
    $('tillCamera').hidden = true;
    $('tillCameraOpen').setAttribute('aria-pressed', 'false');
  }
  $('tillCameraOpen').addEventListener('click', function () {
    if (cameraWanted) { closeCamera(); return; }
    cameraWanted = true;
    this.setAttribute('aria-pressed', 'true');
    $('tillCamera').hidden = false;
    $('tillCameraSay').textContent = 'Opening the camera…';
    window.BarcodeCamera.start($('tillCamera').querySelector('video'), function (code) {
      scanned(code).then(function (text) { $('tillCameraSay').textContent = text; });
    }).then(function (stop) {
      if (!cameraWanted) { stop(); return; } // closed while it was opening
      if (stopCamera) stopCamera();
      stopCamera = stop;
      $('tillCameraSay').textContent = 'Hold the barcode inside the frame.';
    }).catch(function (error) { if (cameraWanted) $('tillCameraSay').textContent = error.message; });
  });
  $('tillCameraClose').addEventListener('click', closeCamera);
  window.addEventListener('pagehide', closeCamera);
  document.addEventListener('visibilitychange', function () { if (document.hidden && cameraWanted) closeCamera(); });

  // ── Guests and open bills ──
  function chooseGuest(next) {
    if (busy) return;
    if (step === 'done') newSale();
    guest = next;
    bill = null;
    billLoading = false;
    $('tillGuestInput').value = '';
    $('tillGuestList').hidden = true;
    showStep('cart');
    draw();
    drawBills();
    if (guest && Number(guest.open_bill_total) > 0) loadBill();
  }
  function loadBill() {
    const id = guest.id;
    billLoading = true; // no paying before it is known what is owed
    drawTotals();
    return getJson(url.billUrl.replace('/0/', '/' + id + '/')).then(function (data) {
      if (!guest || guest.id !== id) return;
      billLoading = false;
      bill = data.bill;
      draw();
    }).catch(function () { warn("The guest's open bill could not be loaded. Look at your connection and choose the guest again."); });
  }
  function drawBills() {
    const count = $('tillBillCount');
    count.textContent = bills.length;
    count.hidden = !bills.length;
    const box = $('tillBills');
    box.replaceChildren();
    if (!bills.length) {
      const empty = el('div', 'ui-empty');
      empty.append(icon('receipt-text'), el('strong', '', 'No open bills'), el('p', '', 'Choose a checked-in guest and add products to their bill.'));
      box.append(empty);
    }
    bills.forEach(function (row) {
      const button = el('button', 'till-row' + (guest && guest.id === row.guest_id ? ' is-chosen' : ''));
      button.type = 'button';
      const who = el('span'), sum = el('span');
      who.append(el('b', '', row.guest_name), el('small', '', (row.active_stay ? row.room || 'Checked in' : 'Checked out') + ' · ' + row.ticket));
      sum.append(el('b', '', money(cents(row.total))), el('small', '', row.item_count + (row.item_count === 1 ? ' line' : ' lines')));
      button.append(who, sum);
      button.addEventListener('click', function () {
        chooseGuest({ id: row.guest_id, name: row.guest_name, room: row.room, active_stay: row.active_stay, open_bill_total: row.total });
        openTicket(true);
      });
      box.append(button);
    });
    drawIcons();
  }
  function refreshBills() {
    return getJson(url.billsUrl).then(function (data) { bills = data.bills; drawBills(); }).catch(function () { /* the old list stays */ });
  }

  let asked = 0;
  function findGuests() {
    const turn = asked += 1;
    getJson(url.guestsUrl + '?q=' + encodeURIComponent($('tillGuestInput').value.trim())).then(function (data) {
      if (turn !== asked) return;
      const list = $('tillGuestList');
      list.replaceChildren();
      if (!data.guests.length) list.append(el('p', 'ui-muted', 'No guest found. You can sell to them as a walk-in.'));
      data.guests.forEach(function (row) {
        const button = el('button', 'till-row');
        button.type = 'button';
        const who = el('span'), owes = el('span');
        who.append(el('b', '', row.name), el('small', '', (row.active_stay ? row.room || 'Checked in' : 'Not checked in') + (row.phone ? ' · ' + row.phone : '')));
        if (Number(row.open_bill_total) > 0) owes.append(el('small', 'is-open', 'Bill ' + money(cents(row.open_bill_total))));
        button.append(who, owes);
        button.addEventListener('click', function () { chooseGuest(row); });
        list.append(button);
      });
      list.hidden = false;
    }).catch(function () { if (turn === asked) warn('Guests could not be loaded. Look at your connection.'); });
  }
  let guestTimer = 0;
  $('tillGuestInput').addEventListener('input', function () { window.clearTimeout(guestTimer); guestTimer = window.setTimeout(findGuests, 220); });
  $('tillGuestInput').addEventListener('focus', findGuests);
  $('tillGuestInput').addEventListener('click', function () { if ($('tillGuestList').hidden) findGuests(); });
  document.addEventListener('click', function (event) {
    if (!$('tillGuestFind').contains(event.target)) { asked += 1; $('tillGuestList').hidden = true; }
  });
  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    if (!$('tillGuestList').hidden) $('tillGuestList').hidden = true;
    else if (step === 'pay' && !busy) backToCart();
    else openTicket(false);
  });

  // ── Paying ──
  let payOpened = 0;
  function backToCart() { showStep('cart'); warn(''); draw(); }
  function pay(how) {
    const t = sums();
    method = how;
    payOpened = Date.now();
    warn('');
    say($('tillPayError'), '');
    showStep('pay');
    $('tillPayTitle').textContent = METHODS[how] + ' payment';
    $('tillPayFor').textContent = (guest ? guest.name : 'Walk-in') + (t.withBill ? ' · with the open bill' : '');
    $('tillDue').textContent = money(t.due);
    $('tillCash').hidden = how !== 'cash' || !t.due;
    $('tillUpi').hidden = how !== 'upi' || !t.due;
    $('tillCard').hidden = how !== 'card' || !t.due;
    $('tillFinish').textContent = !t.due ? 'Finish' : how === 'cash' ? 'Paid ' + money(t.due) : how === 'upi' ? 'Received ' + money(t.due) : 'Card paid ' + money(t.due);
    $('tillGiven').value = '';
    // The notes a guest is likely to hand over for this amount.
    const notes = $('tillNotes');
    notes.replaceChildren();
    const likely = [5000, 10000, 20000, 50000].map(function (note) { return Math.ceil(t.due / note) * note; });
    Array.from(new Set(likely)).filter(function (value) { return value > t.due; }).sort(function (a, b) { return a - b; }).slice(0, 4).forEach(function (value) {
      const button = el('button', '', money(value));
      button.type = 'button';
      button.addEventListener('click', function () { $('tillGiven').value = value / 100; change(); });
      notes.append(button);
    });
    change();
    $('tillUpiAmount').value = plain(t.due);
    $('tillUpiMethod').value = how;
    changed($('tillUpiMethod')); // app.js shows the QR for this amount
    drawIcons();
  }
  function change() {
    stopAsking();
    const given = $('tillGiven').value === '' ? null : cents($('tillGiven').value);
    const back = given === null ? 0 : given - sums().due;
    const box = $('tillChange');
    box.hidden = !given || !back;
    box.classList.toggle('is-short', back < 0);
    box.querySelector('span').textContent = back < 0 ? 'Still missing' : 'Give back';
    box.querySelector('strong').textContent = money(Math.abs(back));
    $('tillFinish').disabled = busy || (method === 'cash' && back < 0);
    return Math.max(back, 0);
  }
  $('tillGiven').addEventListener('input', change);
  $('tillGiven').addEventListener('keydown', function (event) { if (event.key === 'Enter' && !$('tillFinish').disabled) $('tillFinish').click(); });
  $('tillPay').addEventListener('click', function (event) {
    const button = event.target.closest('button');
    if (button && !button.disabled) pay(button.dataset.pay);
  });
  $('tillPayBack').addEventListener('click', function () { if (!busy) backToCart(); });
  // Money and bills need two separate taps, so a brushed button records nothing.
  function stopAsking() {
    if (!asking) return;
    window.clearTimeout(asking.timer);
    asking.button.classList.remove('is-asking');
    asking.button.textContent = asking.label;
    asking = null;
  }
  function askTwice(button, question, go) {
    if (busy) return;
    if (asking && asking.button === button) {
      if (Date.now() - asking.since < 400) return; // one shaky tap, not two
      stopAsking();
      go();
      return;
    }
    stopAsking();
    asking = { button: button, label: button.textContent, since: Date.now(), timer: window.setTimeout(stopAsking, 5000) };
    button.classList.add('is-asking');
    button.textContent = question;
  }
  $('tillFinish').addEventListener('click', function () {
    // Sits where Cash / UPI / Card were: a double tap there is not a payment.
    if (Date.now() - payOpened < 500) return;
    askTwice(this, sums().due ? 'Tap again: ' + money(sums().due) + (method === 'cash' ? ' cash' : method === 'upi' ? ' by UPI' : ' by card') + ' received' : 'Tap again to finish', function () { send(method); });
  });
  $('tillToBill').addEventListener('click', function () {
    askTwice(this, 'Tap again to add ' + money(sums().items) + ' to the bill', function () { send('room_bill'); });
  });
  $('tillNew').addEventListener('click', function () { newSale(); openTicket(false); });

  function send(how) {
    if (busy) return;
    const t = sums();
    const toBill = how === 'room_bill';
    const settleOnly = !toBill && !cart.size;
    const back = how === 'cash' ? change() : 0;
    const error = toBill ? $('tillCartError') : $('tillPayError');
    const button = toBill ? $('tillToBill') : $('tillFinish');
    const label = button.textContent;
    const body = { payment_method: how, notes: $('tillNote').value, discount: toBill ? '0' : plain(t.discount) };
    if (!toBill) body.expected_total = plain(t.due);
    if (!settleOnly) {
      body.cart = Array.from(cart, function (line) { return { product_id: line[0], quantity: line[1] }; });
      body.guest_id = guest && guest.id;
      body.settle_open_bill = !toBill && t.withBill;
    }
    busy = true;
    say(error, '');
    till.classList.add('is-busy');
    button.disabled = true;
    button.textContent = 'Saving…';
    fetch(settleOnly ? url.settleUrl.replace('/0/', '/' + guest.id + '/') : url.saleUrl, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': url.csrf }, body: JSON.stringify(body),
    }).then(function (response) {
      return response.json().catch(function () { throw new Error('unreadable'); });
    }).then(function (data) {
      if (!data.success) { say(error, data.error || 'The sale was not saved.'); beep(false); return; }
      done(data, how, toBill ? t.items : t.due, back);
    }).catch(function () {
      // It may have been saved before the answer was lost, so never just "try again".
      say(error, 'No answer from the server. Reload the page and look under Recent before you try again, so it is not sold twice.');
      beep(false);
    }).finally(function () {
      busy = false;
      till.classList.remove('is-busy');
      button.disabled = false;
      button.textContent = label;
      drawTotals();
    });
  }

  function done(data, how, total, back) {
    const name = guest ? guest.name : 'Walk-in';
    cart.forEach(function (qty, id) { products.get(id).stock -= qty; });
    $('tillDoneTitle').textContent = how === 'room_bill' ? money(total) + ' added to the bill' : money(total) + ' paid';
    $('tillDoneText').textContent = how === 'room_bill'
      ? name + ' now owes ' + money(cents(data.total)) + ' on this bill.'
      : name + ' · ' + METHODS[how] + ' · ' + data.bill_number;
    $('tillDoneChange').hidden = !back;
    $('tillDoneChange').querySelector('strong').textContent = money(back);
    $('tillReceipt').href = data.redirect;
    addRecent(data, name, how);
    cart = new Map();
    guest = null;
    bill = null;
    draw();
    showStep('done');
    drawIcons();
    beep(true);
    $('tillDoneTitle').focus({ preventScroll: true });
    refreshBills();
  }
  function addRecent(data, name, how) {
    const old = $('tillRecent').querySelector('[href="' + data.redirect + '"]');
    if (old) old.remove();
    const row = el('a', 'till-row'), who = el('span'), sum = el('span');
    row.href = data.redirect;
    who.append(el('b', '', name), el('small', '', data.bill_number + ' · just now'));
    sum.append(el('b', '', money(cents(data.total))), el('small', how === 'room_bill' ? 'is-open' : '', METHODS[how] || 'Open bill'));
    row.append(who, sum);
    $('tillRecent').prepend(row);
    if ($('tillNoRecent')) $('tillNoRecent').hidden = true;
  }

  // ── Products / Open bills / Recent ──
  till.querySelectorAll('[data-view]').forEach(function (tab) {
    tab.addEventListener('click', function () {
      till.querySelectorAll('[data-view]').forEach(function (other) { other.setAttribute('aria-selected', other === tab); });
      till.querySelectorAll('[data-panel]').forEach(function (panel) { panel.hidden = panel.dataset.panel !== tab.dataset.view; });
      if (tab.dataset.view !== 'products') closeCamera();
      if (tab.dataset.view === 'bills') refreshBills();
    });
  });

  // ── Start: a sale interrupted by a reload carries on ──
  let saved = null;
  try { saved = JSON.parse(window.sessionStorage.getItem(SAVED) || 'null'); } catch (error) { saved = null; }
  ((saved && saved.cart) || []).forEach(function (line) {
    const product = products.get(line[0]);
    if (product && product.stock > 0) cart.set(line[0], Math.min(Number(line[1]) || 1, product.stock));
  });
  const first = readJson('tillInitialGuest');
  const before = saved && saved.guest;
  if (first && before && before.id !== first.id) cart = new Map(); // that sale was somebody else's
  // Any bill is read again, it may have changed since.
  chooseGuest(first || (before && Object.assign({}, before, { open_bill_total: 1 })) || null);
  // Not on a phone: the keyboard would cover the products.
  if (window.matchMedia('(hover: hover) and (pointer: fine)').matches) $('tillSearch').focus({ preventScroll: true });
}());
