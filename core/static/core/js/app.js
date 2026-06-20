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
      toggle.addEventListener('click', function () {
        shell.classList.toggle('sidebar-collapsed');
        toggle.setAttribute('aria-expanded', String(!shell.classList.contains('sidebar-collapsed')));
      });
    }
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
      document.querySelectorAll('.side-nav a').forEach(function (link) {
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
