/* Keeps "Today at the desk" fresh: when another check-in arrives by QR (or a
   colleague finishes one), the lists are fetched again without a reload. */
(function () {
  'use strict';
  if (!document.getElementById('deskToday')) return;
  function refresh() {
    return fetch(window.location.href).then(function (response) {
      if (!response.ok) throw new Error(response.status);
      return response.text();
    }).then(function (html) {
      const fresh = new DOMParser().parseFromString(html, 'text/html').getElementById('deskToday');
      const old = document.getElementById('deskToday');
      if (!fresh || old.contains(document.activeElement)) return; // never under somebody's finger
      old.replaceWith(document.adoptNode(fresh));
      if (window.lucide) window.lucide.createIcons();
    });
  }
  window.setInterval(function () {
    if (document.hidden) return;
    const box = document.getElementById('deskToday');
    fetch(box.dataset.poll).then(function (response) { return response.json(); }).then(function (data) {
      if (String(data.pending_count) !== box.dataset.pending) return refresh();
    }).catch(function () { /* the next round tries again */ });
  }, 20000);
}());
