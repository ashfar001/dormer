/* "Check in guest": the list follows the typing. Without JavaScript the form
   still works with Enter. */
(function () {
  'use strict';
  const form = document.getElementById('deskFind');
  const input = form.elements.q;
  let timer = 0;
  let asked = null;
  function look() {
    window.clearTimeout(timer);
    const query = input.value.trim();
    if (asked) asked.abort();
    asked = new AbortController();
    const url = window.location.pathname + (query ? '?q=' + encodeURIComponent(query) : '');
    fetch(url, { signal: asked.signal }).then(function (response) {
      if (!response.ok) throw new Error(response.status);
      return response.text();
    }).then(function (html) {
      const fresh = new DOMParser().parseFromString(html, 'text/html').getElementById('deskResults');
      if (!fresh) { window.location.href = url; return; } // signed out, for example
      document.getElementById('deskResults').replaceWith(document.adoptNode(fresh));
      document.getElementById('deskNew').href = fresh.dataset.new;
      window.history.replaceState(null, '', url);
      if (window.lucide) window.lucide.createIcons();
    }).catch(function (error) {
      if (error.name !== 'AbortError') form.submit();
    });
  }
  input.addEventListener('input', function () {
    window.clearTimeout(timer);
    timer = window.setTimeout(look, 250);
  });
  form.addEventListener('submit', function (event) { event.preventDefault(); look(); });
}());
