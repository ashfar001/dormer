// Location check while a shift is open: on page load, then every 5 minutes
// while the app is on screen. The server decides whether the person has left
// (attendance/services.py record_ping). A closed or locked phone can't be
// checked by a website, so the check runs again as soon as the app is opened.
(function () {
  const config = document.querySelector('[data-attendance-ping]');
  if (!config || !navigator.geolocation) return;
  const urls = config.dataset.urls.split(' ').filter(Boolean);
  const onAttendancePage = window.location.pathname === config.dataset.attendanceUrl;
  const INTERVAL = 5 * 60 * 1000;
  let lastRun = 0;
  let stopped = false;

  function send(url, coords) {
    return fetch(url, {
      method: 'POST',
      headers: { 'X-CSRFToken': config.dataset.csrf, 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ latitude: coords.latitude, longitude: coords.longitude, accuracy: coords.accuracy }),
    }).then(function (response) { return response.json(); });
  }

  function showEnded() {
    stopped = true;
    if (onAttendancePage) { window.location.replace(config.dataset.attendanceUrl); return; }
    // Never navigate away on our own: a half-filled form could be open.
    const note = document.createElement('div');
    note.className = 'attendance-ended-note';
    note.setAttribute('role', 'alert');
    const text = document.createElement('span');
    text.textContent = 'You are away from the property, so your shift has ended.';
    const link = document.createElement('a');
    link.href = config.dataset.attendanceUrl;
    link.textContent = 'See my attendance';
    note.append(text, link);
    document.body.appendChild(note);
  }

  function say(text) {
    const status = onAttendancePage && document.getElementById('attendance-check');
    if (status) status.textContent = text;
  }

  function check() {
    if (stopped || document.visibilityState !== 'visible' || Date.now() - lastRun < 60 * 1000) return;
    lastRun = Date.now();
    navigator.geolocation.getCurrentPosition(function (position) {
      Promise.all(urls.map(function (url) { return send(url, position.coords); })).then(function (results) {
        if (results.some(function (result) { return result.state === 'ended'; })) showEnded();
        else if (results.some(function (result) { return result.state === 'inside'; })) say('Confirmed: you are at the property.');
        else if (results.some(function (result) { return result.state === 'outside'; })) say('You seem to be away from the property.');
        else say('Your location is not clear enough. Go near a window and open this page again.');
      }).catch(function () { say('No connection. Open this page again in a moment.'); });
    }, function () { say('Your location could not be read. Allow location for this app, then open this page again.'); },
    { enableHighAccuracy: true, timeout: 20000, maximumAge: 30000 });
  }

  function start() {
    check();
    window.setInterval(check, INTERVAL);
    document.addEventListener('visibilitychange', check);
  }

  // Only the attendance page may trigger the browser's permission question.
  if (onAttendancePage) { start(); return; }
  if (navigator.permissions && navigator.permissions.query) {
    navigator.permissions.query({ name: 'geolocation' }).then(function (permission) {
      if (permission.state === 'granted') start();
    }).catch(function () {});
  }
}());
