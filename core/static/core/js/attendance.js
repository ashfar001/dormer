(function () {
  const buttons = document.querySelectorAll('.attendance-btn');
  if (!buttons.length) return;

  buttons.forEach(function (button) {
    button.addEventListener('click', function () {
      // data-ask, not data-confirm: app.js also handles data-confirm and would ask twice.
      if (button.dataset.ask && window.showConfirmDialog) {
        window.showConfirmDialog(button.dataset.ask, function () { locateThenPost(button); });
      } else {
        locateThenPost(button);
      }
    });
  });

  function setStatus(button, text) {
    const status = document.getElementById(button.dataset.statusTarget);
    if (status) status.textContent = text;
  }

  function locateThenPost(button) {
    const ending = button.dataset.action === 'clock-out';
    // Ending work must always be possible, so a missing location only stops clock-in.
    function withoutLocation(message) {
      if (ending) { post(button, {}); return; }
      button.disabled = false;
      setStatus(button, message);
    }
    button.disabled = true;
    if (!navigator.geolocation) { withoutLocation('Geolocation is not supported on this device.'); return; }
    navigator.geolocation.getCurrentPosition(function (position) {
      post(button, { latitude: position.coords.latitude, longitude: position.coords.longitude });
    }, function () {
      withoutLocation('Location permission is required to clock in.');
    }, { enableHighAccuracy: true, timeout: 10000 });
  }

  function post(button, fields) {
    fetch(button.dataset.url, {
      method: 'POST',
      headers: { 'X-CSRFToken': button.dataset.csrf, 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams(fields),
    }).then(function (response) { return response.json(); }).then(function (data) {
      if (data.ok) { window.location.reload(); return; }
      button.disabled = false;
      if (data.needs_left_at) { askLeaveTime(button, fields, data); return; }
      setStatus(button, data.error || 'Action failed.');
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
