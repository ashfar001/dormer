// The full booking form in an overlay, so nobody leaves the page they are on.
//
//   BookingForm.open('/bookings/add/?beds=4', { values: { name, mobile, … }, onDone(message) {} });
//
// It is the ordinary form page in a frame (?panel=1 leaves out the menus), so
// there is one booking form. A saved booking answers with data-panel-done.
(function () {
  'use strict';
  const full = document.getElementById('bookingFormDialog');
  const frame = full.querySelector('iframe');
  let options = {};
  let typed = null; // what was already filled in on the page
  let changed = false;

  function open(url, next) {
    options = next || {};
    typed = options.values || null;
    changed = false;
    full.classList.add('is-loading');
    frame.src = url + (url.indexOf('?') === -1 ? '?' : '&') + 'panel=1';
    full.showModal();
  }
  function close() {
    if (full.open) full.close();
    frame.src = 'about:blank';
  }
  function askClose() {
    if (changed) window.showConfirmDialog('Close without saving this booking?', close); else close();
  }

  frame.addEventListener('load', function () {
    let inside = null;
    try { inside = frame.contentDocument; } catch (error) { /* not our page */ }
    if (!full.open || inside && inside.URL === 'about:blank') return;
    const done = inside && inside.querySelector('[data-panel-done]');
    const form = inside && inside.querySelector('[data-booking-form]');
    if (done) {
      const message = done.dataset.panelDone;
      close();
      if (options.onDone) options.onDone(message);
      return;
    }
    if (!form) { window.location.href = full.dataset.page; return; } // signed out, for example
    full.classList.remove('is-loading');
    if (typed && (typed.name || typed.mobile)) {
      form.elements.guest_mode.value = 'new';
      form.elements.new_guest_name.value = typed.name;
      form.elements.new_guest_mobile.value = typed.mobile;
      form.elements.new_guest_gender.value = typed.gender;
      changed = true;
    }
    if (typed && typed.price) form.elements.price.value = typed.price;
    form.elements.guest_mode.dispatchEvent(new frame.contentWindow.Event('change', { bubbles: true }));
    typed = null;
    form.addEventListener('input', function () { changed = true; });
    inside.addEventListener('keydown', function (event) { if (event.key === 'Escape' && !inside.querySelector('dialog[open]')) askClose(); });
  });
  full.querySelector('[data-close]').addEventListener('click', askClose);
  full.addEventListener('cancel', function (event) { event.preventDefault(); askClose(); });

  window.BookingForm = { open: open, isOpen: function () { return full.open; } };
}());
