# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Dormer PMS — a Django 6 hostel/property management MVP. Server-rendered Django templates (no React, no DRF/JWT API). Core flow: guest self-service check-in via QR/OTP, receptionist review/approval, bed assignment, plus inventory, finance, and reporting for property operations. See `doc.md` for the phase-by-phase feature scope and explicitly deferred items (AI OCR/face recognition, live OTA API calls, Celery/Redis, S3/R2 storage, PWA/offline).

## Commands

```bash
python3 manage.py runserver              # dev server
python3 manage.py check
python3 manage.py makemigrations
python3 manage.py migrate
python3 manage.py test                   # all tests
python3 manage.py test guests            # single app
python3 manage.py test guests.tests.DormerPMSTestCase.test_name  # single test
python3 manage.py expire_checkins             # expire stale GuestCheckinSessions
python3 manage.py compress_guest_images       # compress stored guest ID/live photos
python3 manage.py delete_expired_guest_files  # purge files past GUEST_FILE_RETENTION_DAYS
```

Deployment is to Render (`build.sh`, `render.yaml`, `Procfile`, `RENDER_DEPLOY.md`); static files via WhiteNoise, DB via `DATABASE_URL` (Postgres in prod, SQLite locally).

## Architecture

### App boundaries

- **accounts** — `StaffProfile` (role-based: super_admin/property_admin/receptionist/accountant/inventory_staff), tied to a `Property`. `StaffActivityMiddleware` stamps `last_seen_at`/`last_action`/`device_info` on every authenticated request.
- **properties** — `Property` → `Floor` → `Room` (has `dorm_gender`: male/female/mixed) → `Bed` (status: available/occupied/cleaning/maintenance/reserved/blocked, plus `reserved_by_session`/`locked_until` for temporary holds during check-in).
- **guests** — the core check-in pipeline; see below.
- **bookings**, **inventory**, **finance**, **integrations**, **reports** — Phase 2/3 modules layered on top of guests/properties (OTA scaffolds, stock, payments/expenses, operational reports).
- **audit** — single `AuditLog` model; write via `audit.utils.log_action(request, action, obj, property, metadata)` from views whenever a sensitive/state-changing action happens (approvals, rejections, checkouts, room changes, document access).
- **core** — shared urls/views (home, health check) and `core.context_processors.shell_context` (injected into every template).

### Guest check-in pipeline (guests app)

This is the central workflow — most business logic and complexity lives here.

1. **QR entry**: `guests/qr_urls.py` → `qr_start` view, scoped by `property_code`.
2. **Session state machine**: `GuestCheckinSession` (`guests/models.py`) drives progress through `Status`: started → otp_verified → details_submitted → id_uploaded → pending_reception → approved/rejected/expired. Sessions expire 6 hours after creation (`new_expiry()`); `expire_checkins` management command sweeps stale ones via `GuestCheckinSessionQuerySet.expired()`.
3. **OTP**: handled by `guests/otp_service.py` (`generate_otp`, `verify_otp`, `check_rate_limit`) — do not use the legacy `GuestCheckinSession.verify_otp()` model method for new code, it just delegates there. `OTP_DEV_SHORTCUT` (`123456`) is always valid when `DEBUG=True`; rate limiting/expiry configured via `OTP_RATE_LIMIT`/`OTP_EXPIRY_SECONDS` in settings.
4. **Guest-facing views**: `guests/views.py` + `guests/urls.py` — mobile entry, OTP verify, detail form, ID upload, waiting screen. Public, unauthenticated, session-scoped by `session_id` (UUID).
5. **Reception views**: `guests/reception_views.py` (largest file in the app, ~840 lines) + `guests/reception_urls.py` — staff-authenticated dashboard: duplicate-guest detection, `GuestFlag` visibility (blacklisted/suspicious/payment_issue/previous_incident), webcam live-photo capture (`GuestLivePhoto`), approve/reject, bed assignment.
6. **Core transitions live in `guests/services.py`**, not in views: `approve_checkin`, `change_room`, `checkout_stay`, `expire_pending_sessions`. Put new state-transition logic here so it's testable independent of request/response handling.
7. **Stay records**: on approval, a `GuestStay` is created (status pending/approved/rejected/checked_out; `payment_status` unpaid/partial/paid/refunded). `GuestStay.clean()` enforces bed/property match and dorm gender rules (`Room.allows_guest_gender`) and requires `room_price` for walk-ins. `RoomChange` and `GuestStayNote` track mid-stay events.
8. **Sensitive files**: guest ID documents (`GuestDocument`) and live photos (`GuestLivePhoto`) are stored via `guests/storage.py` (`PrivateMediaStorage`, under `PRIVATE_MEDIA_ROOT`, not public `MEDIA_ROOT`) and served only through authenticated views in `guests/secure_views.py` / `guests/secure_urls.py` (`/secure/documents/<pk>/`, `/secure/live-photos/<pk>/`) — never link to these files directly by media URL. Files get `delete_after` set from `GUEST_FILE_RETENTION_DAYS` (180 days) and are purged by `delete_expired_guest_files`; `guests/image_utils.py` handles compression (also run standalone via `compress_guest_images`).

### Cross-app coupling to keep in mind

- `Bed.reserved_by_session` and `locked_until` create a soft-lock between `properties` and `guests` during the check-in→approval window — always release/expire holds through `guests/services.py`, not by editing `Bed` directly.
- `GuestStay`/`GuestCheckinSession` both carry duplicated booking-source/room-price fields (`booking_source_label`, `room_price_label` properties on each) — when adding a new `BookingSource` choice or pricing rule, update both models.
- Tests conventionally set up `Property`, `Room`(s) with differing `dorm_gender`, `Bed`(s), and a `StaffProfile`-linked user scoped to a property — see `guests/tests.py::DormerPMSTestCase.setUp` as the reference pattern other app test files follow (`inventory/tests.py`, `finance/tests.py`).
