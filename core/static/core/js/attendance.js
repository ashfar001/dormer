(function () {
  const buttons = document.querySelectorAll('.attendance-btn');
  if (!buttons.length) return;

  buttons.forEach(function (button) {
    button.addEventListener('click', function () {
      if (button.dataset.confirm && window.showConfirmDialog) {
        window.showConfirmDialog(button.dataset.confirm, function () { doAttendanceAction(button); });
      } else {
        doAttendanceAction(button);
      }
    });
  });

  function doAttendanceAction(button) {
      const status = document.getElementById(button.dataset.statusTarget);
      if (!navigator.geolocation) {
        if (status) status.textContent = 'Geolocation is not supported on this device.';
        return;
      }
      button.disabled = true;
      navigator.geolocation.getCurrentPosition(
        function (position) {
          const payload = new URLSearchParams();
          payload.append('latitude', position.coords.latitude);
          payload.append('longitude', position.coords.longitude);
          fetch(button.dataset.url, {
            method: 'POST',
            headers: {
              'X-CSRFToken': button.dataset.csrf,
              'Content-Type': 'application/x-www-form-urlencoded'
            },
            body: payload
          }).then((response) => response.json())
            .then((data) => {
              if (data.ok) {
                window.location.reload();
              } else {
                button.disabled = false;
                if (status) status.textContent = data.error || 'Action failed.';
              }
            })
            .catch(() => {
              button.disabled = false;
              if (status) status.textContent = 'Action failed.';
            });
        },
        function () {
          button.disabled = false;
          if (status) status.textContent = 'Location permission is required to clock in/out.';
        },
        { enableHighAccuracy: true, timeout: 10000 }
      );
  }

  // A session left open past AttendanceRecord.STALE_OPEN_HOURS is flagged
  // server-side as `data-attendance-stale` — nudge the staff member in
  // case they left the tab open (or come back to it) without clocking out.
  const staleEls = document.querySelectorAll('[data-attendance-stale]');
  if (staleEls.length && 'Notification' in window) {
    const notify = function () {
      staleEls.forEach(function (el) {
        const property = el.dataset.staleProperty || 'your property';
        const since = el.dataset.staleSince || '';
        new Notification('Are you still there?', {
          body: `Still clocked in at ${property}${since ? ' since ' + since : ''} — clock out if your shift has ended.`,
          tag: 'attendance-stale-' + property,
        });
      });
    };
    if (Notification.permission === 'granted') {
      notify();
    } else if (Notification.permission !== 'denied') {
      Notification.requestPermission().then(function (permission) {
        if (permission === 'granted') notify();
      });
    }
  }
}());
