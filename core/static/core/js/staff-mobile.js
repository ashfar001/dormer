/*
  Mobile staff shell behaviour: the account sheet behind the Profile tab and
  the live "hours worked so far" counter on the dashboard.

  Both are progressive enhancements — the sheet's contents are reachable from
  the sidebar, and the work-hours card is already rendered server-side with
  the value at page load.
*/
(function () {
  const sheet = document.getElementById('accountSheet');
  const backdrop = document.querySelector('[data-account-backdrop]');
  const triggers = document.querySelectorAll('[data-account-sheet]');

  if (sheet && backdrop && triggers.length) {
    const setOpen = function (open) {
      sheet.hidden = !open;
      backdrop.hidden = !open;
      document.body.style.overflow = open ? 'hidden' : '';
      triggers.forEach(function (trigger) {
        trigger.setAttribute('aria-expanded', String(open));
      });
      if (open) sheet.querySelector('a, button').focus({ preventScroll: true });
    };

    triggers.forEach(function (trigger) {
      trigger.addEventListener('click', function () {
        setOpen(sheet.hidden);
      });
    });
    backdrop.addEventListener('click', function () { setOpen(false); });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && !sheet.hidden) setOpen(false);
    });
    // "All sections" hands off to the existing sidebar drawer, so close the
    // sheet first or the two overlays stack.
    sheet.querySelectorAll('[data-mobile-sidebar]').forEach(function (button) {
      button.addEventListener('click', function () { setOpen(false); });
    });
  }

  const counter = document.querySelector('[data-live-duration]');
  if (counter) {
    const startedAt = Number(counter.dataset.liveDuration) * 1000;
    const render = function () {
      const minutes = Math.max(0, Math.floor((Date.now() - startedAt) / 60000));
      counter.textContent = Math.floor(minutes / 60) + 'h ' + String(minutes % 60).padStart(2, '0') + 'm';
    };
    render();
    setInterval(render, 30000);
  }
}());
