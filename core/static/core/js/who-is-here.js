/* Keeps the "Who is here" list fresh while the page is on screen. */
(function () {
  'use strict';
  function refresh() {
    const now = document.querySelector('[data-who-is-here]');
    if (document.hidden || !now || now.contains(document.activeElement)) return;
    fetch(window.location.href, { credentials: 'same-origin' }).then(function (response) {
      return response.ok ? response.text() : '';
    }).then(function (html) {
      const next = new DOMParser().parseFromString(html, 'text/html').querySelector('[data-who-is-here]');
      if (!next || now.contains(document.activeElement)) return;
      now.replaceWith(next);
      if (window.lucide) window.lucide.createIcons();
    }).catch(function () { /* offline: the next round tries again */ });
  }
  window.setInterval(refresh, 30000);
  document.addEventListener('visibilitychange', refresh);
}());
