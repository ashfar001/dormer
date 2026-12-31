// Real push reminders for attendance ("are you still there?"), delivered
// even when the browser/app is closed — via a service worker + Web Push.
//
// iOS Safari only supports this for a PWA added to the Home Screen
// (iOS 16.4+); a regular browser tab can never receive push there, so the
// button below explains that instead of silently failing.
(function () {
  const button = document.querySelector('[data-enable-push]');
  if (!button) return;

  function isStandaloneDisplay() {
    return window.matchMedia && window.matchMedia('(display-mode: standalone)').matches;
  }

  function isIos() {
    return /iphone|ipad|ipod/i.test(navigator.userAgent || '');
  }

  function isIosBrowserTab() {
    // navigator.standalone is iOS Safari's own flag for "launched from the
    // home screen" — matchMedia alone isn't reliable there.
    return isIos() && !window.navigator.standalone && !isStandaloneDisplay();
  }

  function urlBase64ToUint8Array(base64String) {
    const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
    const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
    const rawData = window.atob(base64);
    const outputArray = new Uint8Array(rawData.length);
    for (let i = 0; i < rawData.length; ++i) {
      outputArray[i] = rawData.charCodeAt(i);
    }
    return outputArray;
  }

  function setStatus(text) {
    const status = document.getElementById('push-status');
    if (status) status.textContent = text;
  }

  function saveSubscription(subscription) {
    return fetch(button.dataset.saveUrl, {
      method: 'POST',
      headers: { 'X-CSRFToken': button.dataset.csrf, 'Content-Type': 'application/json' },
      body: JSON.stringify(subscription.toJSON()),
    }).then((response) => response.json());
  }

  function markEnabled() {
    button.disabled = true;
    button.textContent = 'Notifications are on';
    setStatus('');
  }

  function enablePush() {
    if (isIosBrowserTab()) {
      setStatus('On iPhone, add Dormer PMS to your Home Screen first (Share → Add to Home Screen), then reopen it from there to turn on notifications.');
      return;
    }
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) {
      setStatus('Push notifications are not supported on this browser.');
      return;
    }
    button.disabled = true;
    navigator.serviceWorker.register('/sw.js')
      .then(function (registration) {
        return Notification.requestPermission().then(function (permission) {
          if (permission !== 'granted') {
            button.disabled = false;
            setStatus('Notification permission was not granted.');
            return null;
          }
          return registration.pushManager.subscribe({
            userVisibleOnly: true,
            applicationServerKey: urlBase64ToUint8Array(button.dataset.vapidKey),
          });
        });
      })
      .then(function (subscription) {
        if (!subscription) return;
        return saveSubscription(subscription).then(function (data) {
          if (data.ok) {
            markEnabled();
          } else {
            button.disabled = false;
            setStatus(data.error || 'Could not save subscription.');
          }
        });
      })
      .catch(function () {
        button.disabled = false;
        setStatus('Could not enable push notifications on this device.');
      });
  }

  // If already subscribed (e.g. came back to this page), reflect that
  // instead of prompting again.
  if ('serviceWorker' in navigator && 'PushManager' in window) {
    navigator.serviceWorker.getRegistration('/sw.js').then(function (registration) {
      if (!registration) return;
      registration.pushManager.getSubscription().then(function (subscription) {
        if (subscription) markEnabled();
      });
    });
  } else if (isIosBrowserTab()) {
    setStatus('Add Dormer PMS to your Home Screen (Share → Add to Home Screen) to get notifications on iPhone.');
  }

  button.addEventListener('click', enablePush);
}());
