(function () {
  function hydrateIcons() {
    if (window.lucide) {
      window.lucide.createIcons();
    }
  }

  window.addEventListener('load', function () {
    const loader = document.getElementById('loadingScreen');
    if (loader) {
      setTimeout(function () {
        loader.classList.add('is-hidden');
      }, 220);
    }
    hydrateIcons();
  });

  document.addEventListener('DOMContentLoaded', function () {
    hydrateIcons();
    const shell = document.getElementById('appShell');
    const toggle = document.querySelector('[data-toggle-sidebar]');
    const mobileToggle = document.querySelector('[data-mobile-sidebar]');
    const backdrop = document.querySelector('[data-sidebar-backdrop]');

    if (shell && toggle) {
      var syncToggle = function () {
        var collapsed = shell.classList.contains('sidebar-collapsed');
        toggle.setAttribute('aria-expanded', String(!collapsed));
        toggle.setAttribute('aria-label', collapsed ? 'Expand sidebar' : 'Collapse sidebar');
        toggle.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
      };
      try {
        if (localStorage.getItem('shell.sidebarCollapsed') === '1') shell.classList.add('sidebar-collapsed');
      } catch (e) { /* storage unavailable */ }
      syncToggle();
      toggle.addEventListener('click', function () {
        shell.classList.toggle('sidebar-collapsed');
        syncToggle();
        try {
          localStorage.setItem('shell.sidebarCollapsed', shell.classList.contains('sidebar-collapsed') ? '1' : '0');
        } catch (e) { /* storage unavailable */ }
      });
    }

    // "/" jumps to the global guest search (unless you're already typing).
    var globalSearch = document.querySelector('[data-global-search]');
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && shell) shell.classList.remove('mobile-sidebar-open');
      if (!globalSearch || event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
      var target = event.target;
      if (target && target.closest && target.closest('input, textarea, select, [contenteditable="true"]')) return;
      event.preventDefault();
      globalSearch.focus();
    });

    // Close the account menu when clicking anywhere else.
    document.addEventListener('click', function (event) {
      document.querySelectorAll('details.tb-user[open]').forEach(function (menu) {
        if (!menu.contains(event.target)) menu.removeAttribute('open');
      });
    });
    if (shell && mobileToggle) {
      mobileToggle.addEventListener('click', function () {
        shell.classList.add('mobile-sidebar-open');
      });
    }
    if (shell && backdrop) {
      backdrop.addEventListener('click', function () {
        shell.classList.remove('mobile-sidebar-open');
      });
    }
    if (shell) {
      document.querySelectorAll('.side-nav a, .sn-nav a').forEach(function (link) {
        link.addEventListener('click', function () {
          shell.classList.remove('mobile-sidebar-open');
        });
      });
      // Close drawer on resize to desktop
      var closeMobileOnResize = function () {
        if (window.innerWidth > 1024) {
          shell.classList.remove('mobile-sidebar-open');
        }
      };
      window.addEventListener('resize', closeMobileOnResize);
    }

    document.querySelectorAll('[data-open-modal]').forEach(function (button) {
      button.addEventListener('click', function () {
        const modal = document.getElementById(button.dataset.openModal);
        if (modal && typeof modal.showModal === 'function') {
          modal.showModal();
          hydrateIcons();
        }
      });
    });

    document.querySelectorAll('[data-close-modal]').forEach(function (button) {
      button.addEventListener('click', function () {
        const modal = document.getElementById(button.dataset.closeModal);
        if (modal && typeof modal.close === 'function') {
          modal.close();
        }
      });
    });

    document.querySelectorAll('[data-poll-url]').forEach(function (region) {
      const pollUrl = region.dataset.pollUrl;
      const runPoll = function () {
        fetch(pollUrl, { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
          .then(function (response) {
            if (!response.ok) throw new Error('Polling failed');
            return response.json();
          })
          .then(function (payload) {
            Object.keys(payload).forEach(function (key) {
              if (Array.isArray(payload[key]) || typeof payload[key] === 'object') return;
              document.querySelectorAll('[data-live-key="' + key + '"]').forEach(function (node) {
                node.textContent = payload[key];
              });
            });
            region.classList.add('is-live-updated');
            window.setTimeout(function () { region.classList.remove('is-live-updated'); }, 900);
          })
          .catch(function () {
            region.classList.add('is-live-stale');
          });
      };
      window.setInterval(runPoll, 30000);
    });

    const otpInput = document.querySelector('.otp-enhanced-form input[name="otp_code"]');
    const otpBoxes = Array.prototype.slice.call(
      document.querySelectorAll('.otp-row span, .otp-boxes span')
    );
    if (otpInput && otpBoxes.length) {
      const syncOtpBoxes = function () {
        const value = otpInput.value.replace(/\D/g, '').slice(0, otpBoxes.length);
        otpInput.value = value;
        otpBoxes.forEach(function (box, index) {
          box.textContent = value[index] || '';
          box.classList.toggle('active', index === Math.min(value.length, otpBoxes.length - 1));
        });
      };
      otpBoxes.forEach(function (box) {
        box.addEventListener('click', function () {
          otpInput.focus();
        });
      });
      otpInput.addEventListener('input', syncOtpBoxes);
      otpInput.addEventListener('paste', function () {
        window.setTimeout(syncOtpBoxes, 0);
      });
      syncOtpBoxes();
      window.setTimeout(function () { otpInput.focus(); }, 250);
    }

    // ── Toasts (Django messages, rendered server-side in base.html) ──
    document.querySelectorAll('[data-toast-stack] .ds-toast').forEach(function (toastEl, index) {
      window.setTimeout(function () { toastEl.classList.add('is-visible'); }, 30 + index * 60);
      var dismiss = function () {
        toastEl.classList.remove('is-visible');
        window.setTimeout(function () { toastEl.remove(); }, 250);
      };
      var closeBtn = toastEl.querySelector('.ds-toast-close');
      if (closeBtn) closeBtn.addEventListener('click', dismiss);
      window.setTimeout(dismiss, 6000 + index * 400);
    });

    // ── Confirmation dialog for destructive actions ──
    // Usage: add data-confirm="Are you sure?" to a <form> or a submit
    // <button>/<a>. The action only proceeds after the user confirms.
    document.addEventListener('click', function (event) {
      const trigger = event.target.closest('[data-confirm]');
      if (!trigger) return;
      const form = trigger.tagName === 'FORM' ? trigger : trigger.closest('form');
      if (trigger.dataset.confirmed === 'true') return; // already approved, let it through
      event.preventDefault();
      showConfirmDialog(trigger.dataset.confirm || 'Are you sure?', function () {
        trigger.dataset.confirmed = 'true';
        if (form) {
          form.requestSubmit ? form.requestSubmit(trigger.tagName === 'BUTTON' ? trigger : undefined) : form.submit();
        } else if (trigger.tagName === 'A') {
          window.location.href = trigger.href;
        }
      });
    });

    function showConfirmDialog(message, onConfirm) {
      // A native <dialog> (shown via showModal()) rather than a plain
      // fixed-position div: the div version rendered *behind* any other
      // open <dialog> (e.g. the checkout modal) because open dialogs are
      // promoted to the browser's top layer, which ignores z-index from
      // regular DOM content entirely. A second <dialog> stacks correctly
      // above the first — the platform guarantees top-layer ordering.
      const dialog = document.createElement('dialog');
      dialog.className = 'ds-confirm-modal';
      dialog.innerHTML =
        '<p></p>' +
        '<div class="ds-confirm-actions">' +
        '<button type="button" class="button ghost compact" data-cancel>Cancel</button>' +
        '<button type="button" class="button primary compact" data-confirm-yes>Confirm</button>' +
        '</div>';
      dialog.querySelector('p').textContent = message;
      document.body.appendChild(dialog);
      const close = function () { dialog.close(); dialog.remove(); };
      dialog.addEventListener('cancel', close); // Esc key
      dialog.addEventListener('click', function (event) {
        if (event.target === dialog) close(); // click on the backdrop padding, not the content
      });
      dialog.querySelector('[data-cancel]').addEventListener('click', close);
      dialog.querySelector('[data-confirm-yes]').addEventListener('click', function () {
        close();
        onConfirm();
      });
      dialog.showModal();
    }

    // Exposed so a page's own inline script (e.g. the POS "Complete Sale"
    // button, which drives itself via fetch() rather than a plain form
    // submit) can reuse the same branded confirm dialog instead of the
    // browser's native confirm().
    window.showConfirmDialog = showConfirmDialog;

    // ── Password-confirmation dialog for high-sensitivity actions ──
    // Usage: add data-confirm-password="Message" to a <form> or a submit
    // <button>/<a>. Like data-confirm, but collects the signed-in user's
    // own password and submits it as confirm_password for the view to
    // check with request.user.check_password() — e.g. editing/deleting an
    // attendance punch, where a plain yes/no isn't enough accountability.
    document.addEventListener('click', function (event) {
      const trigger = event.target.closest('[data-confirm-password]');
      if (!trigger) return;
      const form = trigger.tagName === 'FORM' ? trigger : trigger.closest('form');
      if (trigger.dataset.confirmed === 'true') return;
      event.preventDefault();
      showPasswordDialog(trigger.dataset.confirmPassword || 'Enter your password to confirm.', function (password) {
        trigger.dataset.confirmed = 'true';
        if (form) {
          let input = form.querySelector('input[name="confirm_password"]');
          if (!input) {
            input = document.createElement('input');
            input.type = 'hidden';
            input.name = 'confirm_password';
            form.appendChild(input);
          }
          input.value = password;
          form.requestSubmit ? form.requestSubmit(trigger.tagName === 'BUTTON' ? trigger : undefined) : form.submit();
        } else if (trigger.tagName === 'A') {
          window.location.href = trigger.href;
        }
      });
    });

    function showPasswordDialog(message, onConfirm) {
      const dialog = document.createElement('dialog');
      dialog.className = 'ds-confirm-modal';
      dialog.innerHTML =
        '<p></p>' +
        '<div class="ds-field">' +
        '<label for="ds-confirm-password-input">Password</label>' +
        '<input type="password" id="ds-confirm-password-input" autocomplete="current-password" data-password-input>' +
        '</div>' +
        '<div class="ds-confirm-actions">' +
        '<button type="button" class="button ghost compact" data-cancel>Cancel</button>' +
        '<button type="button" class="button primary compact" data-confirm-yes>Confirm</button>' +
        '</div>';
      dialog.querySelector('p').textContent = message;
      document.body.appendChild(dialog);
      const input = dialog.querySelector('[data-password-input]');
      const close = function () { dialog.close(); dialog.remove(); };
      dialog.addEventListener('cancel', close); // Esc key
      dialog.addEventListener('click', function (event) {
        if (event.target === dialog) close(); // click on the backdrop padding, not the content
      });
      dialog.querySelector('[data-cancel]').addEventListener('click', close);
      const submit = function () {
        if (!input.value) { input.focus(); return; }
        const password = input.value;
        close();
        onConfirm(password);
      };
      dialog.querySelector('[data-confirm-yes]').addEventListener('click', submit);
      input.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') { event.preventDefault(); submit(); }
      });
      dialog.showModal();
      input.focus();
    }

    window.showPasswordDialog = showPasswordDialog;

    // ── Partial-swap panels (no page reload) ──
    // A container marked data-partial-swap auto-wires every descendant
    // <form> to fetch() its action and swap the response HTML into the
    // container, instead of a normal full-page submit. Used by the loyalty
    // discount redemption flow (both its standalone page and the panel
    // embedded in the checkout modal) and by the Bed Map's status dropdowns
    // (a click there used to reload/re-scroll the whole Stay Calendar page
    // and re-collapse the section) — the CSRF token is read straight off
    // each form's own {% csrf_token %} hidden input, so no page-specific
    // wiring is needed beyond adding the attribute. The X-Requested-With
    // header lets a view tell this fetch apart from a plain (JS-disabled)
    // form submit and answer with just the fragment instead of a redirect.
    document.querySelectorAll('[data-partial-swap]').forEach(function (panel) {
      panel.addEventListener('submit', function (event) {
        const form = event.target.closest('form');
        if (!form || !panel.contains(form)) return;
        event.preventDefault();
        const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
        // Pass the submitter (event.submitter) through to FormData — some
        // forms here have several same-name submit buttons distinguished
        // only by *which* one was clicked (e.g. the bulk status chips), and
        // plain `new FormData(form)` silently drops that value.
        const formData = new FormData(form, event.submitter || undefined);
        const scrollTop = panel.scrollTop;
        panel.classList.add('is-saving');
        // Disable every control in the form, not just a submit button —
        // several of this panel's forms submit from a <select>'s onchange
        // with no submit button at all, and everything gets replaced by
        // the response anyway.
        Array.prototype.forEach.call(form.elements, function (el) { el.disabled = true; });
        fetch(form.action, {
          method: 'POST',
          headers: Object.assign(
            { 'X-Requested-With': 'fetch' },
            csrfInput ? { 'X-CSRFToken': csrfInput.value } : {}
          ),
          body: formData,
        })
          .then(function (response) { return response.text(); })
          .then(function (html) {
            panel.classList.remove('is-saving');
            panel.innerHTML = html;
            panel.scrollTop = scrollTop;
            hydrateIcons();
            // <script> tags set via innerHTML are inert — the browser
            // never runs them — so re-create each one to actually execute
            // it (e.g. loyalty's post-redemption reload-to-refresh-bill).
            panel.querySelectorAll('script').forEach(function (oldScript) {
              const newScript = document.createElement('script');
              Array.prototype.forEach.call(oldScript.attributes, function (attr) {
                newScript.setAttribute(attr.name, attr.value);
              });
              newScript.textContent = oldScript.textContent;
              oldScript.replaceWith(newScript);
            });
          })
          .catch(function () {
            panel.classList.remove('is-saving');
            panel.innerHTML = '<p class="ds-field-error">Something went wrong. Please try again.</p>';
          });
      });
    });

    // ── Quick-tag chips that prefill a text field (e.g. maintenance ticket description) ──
    document.querySelectorAll('[data-fill-target]').forEach(function (group) {
      const target = document.querySelector(group.dataset.fillTarget);
      if (!target) return;
      group.querySelectorAll('[data-fill-text]').forEach(function (chip) {
        chip.addEventListener('click', function () {
          target.value = chip.dataset.fillText;
          target.dispatchEvent(new Event('input'));
          target.focus();
        });
      });
    });

    // ── Live character counter for inputs with a maxlength ──
    document.querySelectorAll('[data-char-counter-for]').forEach(function (counter) {
      const field = document.getElementById(counter.dataset.charCounterFor);
      const max = field && Number(field.getAttribute('maxlength'));
      if (!field || !max) return;
      const sync = function () {
        const length = field.value.length;
        counter.textContent = length + ' / ' + max;
        counter.classList.toggle('is-near-limit', length >= max * 0.85 && length < max);
        counter.classList.toggle('is-at-limit', length >= max);
      };
      field.addEventListener('input', sync);
      sync();
    });

    const countdown = document.querySelector('[data-countdown]');
    if (countdown) {
      let remaining = Number(countdown.dataset.countdown || 30);
      const tick = function () {
        countdown.textContent = '00:' + String(Math.max(remaining, 0)).padStart(2, '0');
        remaining -= 1;
        if (remaining >= 0) window.setTimeout(tick, 1000);
      };
      tick();
    }
  });
}());
