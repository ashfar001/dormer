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

### Database updates

The site is live. Migrations must only add, and a new non-null column needs a `db_default`, so the previous version still works after a rollback. `core/db_backup.py` copies the data before migrations run (`backup_database --if-pending` in `build.sh` and `entrypoint.sh`); going back is described in `RENDER_DEPLOY.md`. The repository is public: never commit data.

### Cross-app coupling to keep in mind

- `Bed.reserved_by_session` and `locked_until` create a soft-lock between `properties` and `guests` during the check-in→approval window — always release/expire holds through `guests/services.py`, not by editing `Bed` directly.
- **Bed availability for dates** has one source: `properties/availability.py` (stays including `extra_beds`, reserved `Booking.beds`, physical status). Anything that gives a bed to someone must call `lock_beds()` then `assert_beds_free()` inside a transaction; never test `Bed.status` alone.
- **Room map**: `properties/map_layout.py` places rooms/beds (null `map_*` fields mean automatic layout), `map_views.map_data` serves it, `core/js/room-map.js` draws the floor plans and bed lists, and `core/js/room-scene.js` the 3D building (three.js, bundled in `core/js/vendor/three.room.min.js`, loaded only when a map is on screen; without WebGL the room is drawn flat). Double-deckers are `Bed.tier` lower/upper pairs: read them through `map_layout.pair_beds`, change them with `set_bed_style`. The same component is used by the Room Map page, bookings, check-in approval and room change.
- **Locks**: `BedLock` keeps beds free of guests for given nights; write it only through `properties/locks.py`. `availability` counts it like a booking (state `locked`).
- **Editing rooms and beds** happens only on the Room Map's Edit tab (`map_views.edit_map`, `room-map-edit.js`): positions save by themselves through `save_map`, everything else posts to the views in `properties/views.py`, which answer JSON to `X-Requested-With: fetch`. `/rooms-beds/` redirects to the Room Map.
- **Stay Calendar**: `properties/stay_calendar.py` arranges rows and bars (bars run midday to midday; overdue guests extend to tonight), and takes bookable nights from `availability.nightly_states`. `core/js/stay-calendar.js` keeps the day strip, the 3D building and the timeline on one selection, and does the dragging: free nights to book (`bookings:quick_booking`) or lock (`properties:add_lock`), bars to move or stretch (each item's `move_url`). The side box (`#scSide`) takes the main menu's place only while nights or a guest are chosen (below 1101px a bottom sheet; with the menu folded, docked right). The full booking form opens in an overlay: `bookings:add_booking` with `?panel=1` in a frame.
- **Dashboard building**: `properties/building_views.py` (who is in which bed now, 14 coming nights, the desk's jobs) feeds `core/js/building.js`, which draws it with `room-scene.js` inside the exterior from `building-shell.js` (walls, windows lit by occupancy, roof, garden; a storey is always 3 m and rooms are only built when somebody looks inside). "Now" counts a guest leaving today as still in bed; coming nights don't. With no single property chosen the dashboard keeps the plain room board. `core/js/booking-form.js` is the shared booking overlay (dashboard and Stay Calendar).
- **What a guest owes** comes from `guests/billing.py` (`build_folio`, `outstanding_balances` for many). Take money for a stay with `guests.services.take_stay_payment`; after anything else that changes the bill, call `refresh_payment_status(stay)`. Totals count only `GuestStay.COUNTED_STATUSES`.
- **Phone numbers** are stored as typed: look a guest up by number with `guests.phones.same_number(number, field)`, never by comparing the text.
- **WhatsApp buttons** are plain `wa.me` links with the text filled in (`guests/whatsapp.py`); the app itself sends nothing. **UPI QR**: `finance/partials/upi_qr.html` next to an amount and a method field, picture from `finance:upi_qr`, paid to `Property.upi_id`; staff confirm by hand that the money arrived.
- **Today at the desk**: `guests/desk.py` (`desk_today`) says who waits, arrives and leaves; the receptionist's home (`core/staff_dashboard.py`), the reception page and the check-in search all show it through `guests/partials/desk_*.html`, and `core/js/desk-today.js` swaps `#deskToday` in when the queue changes. Send staff to the bed step with `redirect_to_bed` (`checkin_detail?bed=1` opens the bed-and-price box; a flagged guest is read first). A refused approval keeps the typed values in the session (`approve-<pk>`).
- **Booking form guest**: one name/number entry; `reception:guest_lookup` suggests known guests, hidden `guest`/`guest_mode` hold the choice, and `BookingForm.known_guest` reuses a guest typed again. `data-stay-nights` and `data-fill` (in `app.js`) are the nights and price shortcuts.
- **Guest POS** (`inventory:guest_purchase`, `core/js/pos.js`, `pages/pos.css`, class prefix `till-`): one page, the sale panel steps cart → pay → done without reloading; recording money or adding to a bill takes two separate taps (`askTwice`). It posts `expected_total`, and the server refuses the sale if prices or the bill changed meanwhile. USB scanners are caught as very fast typing ending in Enter; the camera goes through `core/js/barcode-camera.js` (browser's own reader, else the bundled ZXing). Printed labels are real Code 128 bars from `inventory/barcodes.py`.
- **Bed counters** use `availability.beds_now(beds)`, never `Bed.status`, which can lag behind the guests.
- **Dates from the address bar** go through `core.dates.parse_day`; forms return to the page they were opened from with `core.navigation.came_from` / `safe_path`.
- **Tables**: `app.js` labels `.ui-table` cells so `theme.css` can show each row as a block on phones; on wider screens a last column with buttons stays pinned.
- **Attendance shifts** open and close only through `attendance/services.py`. A website can't track a closed phone, so leaving is detected when the app is next opened, and `close_unconfirmed_shifts` ends shifts with no confirmed location for `ATTENDANCE_AUTO_CLOSE_HOURS`. Shifts not ended at the property set `needs_review`.
- **Staff QR and presence checks**: the fixed code at reception (`attendance/staff_qr.py`, token on `Property`) is asked for by `clock_in`/`clock_out` only where `attendance_qr_required` is on, and always together with the location; ending a shift after leaving still works without it. `attendance/presence.py` decides who is "here" for `/attendance/now/`. "Are you at work?" pushes (`notifications.ask_if_here`, every `Property.presence_check_minutes`) are sent by the loop in `entrypoint.sh` running `send_attendance_reminders`; the answer is the location ping of `/attendance/me/?check=1`. `barcode-camera.js` reads QR codes with `{ qr: true }`.
- `GuestStay`/`GuestCheckinSession` both carry duplicated booking-source/room-price fields (`booking_source_label`, `room_price_label` properties on each) — when adding a new `BookingSource` choice or pricing rule, update both models.
- Tests conventionally set up `Property`, `Room`(s) with differing `dorm_gender`, `Bed`(s), and a `StaffProfile`-linked user scoped to a property — see `guests/tests.py::DormerPMSTestCase.setUp` as the reference pattern other app test files follow (`inventory/tests.py`, `finance/tests.py`).
