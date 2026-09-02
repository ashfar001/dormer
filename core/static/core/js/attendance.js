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
  // Real "are you still there?" reminders (repeating every 4h, even with
  // the app closed) are handled by push-notifications.js + the service
  // worker; [data-attendance-stale] elements here are just the in-page
  // banner rendered by the templates.
}());
