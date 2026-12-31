// Minimal service worker whose only job is showing push notifications for
// attendance reminders ("are you still there?"). No offline caching — this
// project deliberately hasn't taken on full PWA/offline scope yet.

self.addEventListener('install', function (event) {
  self.skipWaiting();
});

self.addEventListener('activate', function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('push', function (event) {
  let data = {};
  if (event.data) {
    try {
      data = event.data.json();
    } catch (e) {
      data = { body: event.data.text() };
    }
  }
  const title = data.title || 'Still at work? Tap to confirm';
  const options = {
    body: data.body || "You're still clocked in — clock out if your shift has ended.",
    icon: '/static/favicon/android-chrome-192x192.png',
    badge: '/static/favicon/favicon-48x48.png',
    tag: data.tag || 'attendance-reminder',
    data: { url: data.url || '/attendance/me/' },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || '/';
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (clientList) {
      for (const client of clientList) {
        // Compare paths only: "/attendance/me/?check=1" must reuse an open
        // "/attendance/me/". Coming back on screen triggers the location check.
        if (new URL(client.url).pathname === new URL(url, self.location.origin).pathname && 'focus' in client) return client.focus();
      }
      if (self.clients.openWindow) return self.clients.openWindow(url);
    })
  );
});
