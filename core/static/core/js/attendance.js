/* The Start work / End work buttons (.attendance-btn).

   Where the property wants a scan (data-scan), a press opens the camera and
   the staff QR code at reception takes the place of "Are you sure?". A code
   already read with the phone's own camera arrives in data-qr. The location is
   sent either way: a photo of the code is worth nothing away from the property. */
(function () {
  'use strict';
  const buttons = document.querySelectorAll('.attendance-btn');
  if (!buttons.length) return;

  buttons.forEach(function (button) {
    button.addEventListener('click', function () {
      if (button.dataset.scan !== undefined) scan(button);
      else if (button.dataset.qr) locateThenPost(button, { qr: button.dataset.qr });
      // data-ask, not data-confirm: app.js also handles data-confirm and would ask twice.
      else if (button.dataset.ask && window.showConfirmDialog) {
        window.showConfirmDialog(button.dataset.ask, function () { locateThenPost(button, {}); });
      } else locateThenPost(button, {});
    });
  });

  function setStatus(button, text, working) {
    const status = document.getElementById(button.dataset.statusTarget);
    if (!status) return;
    status.textContent = text;
    status.classList.toggle('info', Boolean(working));
    status.classList.toggle('bad', !working);
  }

  function isEnding(button) { return button.dataset.action === 'clock-out'; }

  // The QR code holds a web address ending in /attendance/scan/<code>/.
  function staffCode(text) {
    const found = /\/attendance\/scan\/([\w-]+)\/?$/.exec(text.split('?')[0]);
    return found ? found[1] : '';
  }

  function scan(button) {
    const dialog = document.createElement('dialog');
    dialog.className = 'ui-modal attendance-scan';
    dialog.innerHTML =
      '<div class="ui-modal-head"><div><h2></h2><p>Point the camera at the staff QR code at reception.</p></div></div>' +
      '<div class="ui-modal-body"><div class="attendance-scan-view"><video muted playsinline></video><i></i></div>' +
      '<p class="attendance-scan-say" role="status">Opening the camera…</p></div>' +
      '<div class="ui-modal-foot"><button class="ui-btn subtle" type="button" data-away hidden>I already left</button>' +
      '<button class="ui-btn" type="button" data-close>Cancel</button></div>';
    dialog.querySelector('h2').textContent = isEnding(button) ? 'Scan to end work' : 'Scan to start work';
    const say = dialog.querySelector('.attendance-scan-say');
    const away = dialog.querySelector('[data-away]');
    let stop = null;
    let open = true;
    function close() { if (dialog.open) dialog.close(); }
    function pause() { if (document.hidden) close(); }

    away.hidden = !isEnding(button);
    away.addEventListener('click', function () { close(); locateThenPost(button, {}); });
    dialog.querySelector('[data-close]').addEventListener('click', close);
    dialog.addEventListener('close', function () {
      open = false;
      if (stop) stop();
      document.removeEventListener('visibilitychange', pause);
      dialog.remove();
    });
    document.addEventListener('visibilitychange', pause);
    document.body.appendChild(dialog);
    dialog.showModal();
    setStatus(button, '');

    window.BarcodeCamera.start(dialog.querySelector('video'), function (text) {
      if (!open) return;
      const code = staffCode(text);
      if (!code) { say.textContent = 'That is another QR code. Scan the one marked "Staff".'; return; }
      if (navigator.vibrate) navigator.vibrate(60);
      close();
      locateThenPost(button, { qr: code });
    }, { qr: true }).then(function (stopCamera) {
      if (!open) { stopCamera(); return; } // closed while it was opening
      stop = stopCamera;
      say.textContent = 'Hold the code inside the frame.';
    }).catch(function (error) {
      say.textContent = error.message + ' You can also scan the code with your phone\'s own camera app.';
    });
  }

  function locateThenPost(button, fields) {
    // Ending work must always be possible, so a missing location only stops clock-in.
    function withoutLocation(message) {
      if (isEnding(button)) { post(button, fields); return; }
      button.disabled = false;
      setStatus(button, message);
    }
    button.disabled = true;
    setStatus(button, 'Checking that you are at the property…', true);
    if (!navigator.geolocation) { withoutLocation('This phone cannot share its location.'); return; }
    navigator.geolocation.getCurrentPosition(function (position) {
      post(button, Object.assign({}, fields, {
        latitude: position.coords.latitude, longitude: position.coords.longitude,
      }));
    }, function (error) {
      withoutLocation(error.code === 1
        ? 'Location is blocked. Allow it for this site in your phone\'s settings, then try again.'
        : 'Your location could not be found. Turn on location and try again.');
    }, { enableHighAccuracy: true, timeout: 10000 });
  }

  function post(button, fields) {
    fetch(button.dataset.url, {
      method: 'POST',
      headers: { 'X-CSRFToken': button.dataset.csrf, 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams(fields),
    }).then(function (response) { return response.json(); }).then(function (data) {
      // Without the address's ?scan=…, which would offer the next step at once.
      if (data.ok) { window.location.replace(window.location.pathname); return; }
      button.disabled = false;
      if (data.needs_left_at) { setStatus(button, ''); askLeaveTime(button, fields, data); return; }
      setStatus(button, data.error || 'That did not work. Try again.');
    }).catch(function () {
      button.disabled = false;
      setStatus(button, 'Could not reach the server. Try again.');
    });
  }

  function askLeaveTime(button, fields, data) {
    const dialog = document.createElement('dialog');
    dialog.className = 'ui-modal attendance-left-dialog';
    dialog.innerHTML =
      '<form method="dialog"><div class="ui-modal-head"><h2>When did you leave?</h2></div>' +
      '<div class="ui-modal-body"><p>You are not at the property. Enter the time you finished work. Your manager will confirm it.</p>' +
      '<label for="attendance-left-at">Time I left</label><input id="attendance-left-at" type="datetime-local" required></div>' +
      '<div class="ui-modal-foot"><button class="ui-btn subtle" value="cancel" formnovalidate>Cancel</button>' +
      '<button class="ui-btn primary" value="ok">End my shift</button></div></form>';
    const input = dialog.querySelector('input');
    input.min = data.min;
    input.max = data.max;
    input.value = data.max;
    dialog.addEventListener('close', function () {
      if (dialog.returnValue === 'ok' && input.value) {
        button.disabled = true;
        post(button, Object.assign({}, fields, { left_at: input.value }));
      }
      dialog.remove();
    });
    document.body.appendChild(dialog);
    dialog.showModal();
  }
  // Reminders with the app closed are handled by push-notifications.js and the
  // service worker; location checks by attendance-ping.js.
}());
