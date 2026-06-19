# Dormer PMS Phase 1

Dormer PMS is a Django-based hostel/property management MVP focused on QR guest onboarding, OTP verification, receptionist approval, webcam capture, secure ID handling, bed assignment, guest register, and audit logging.

## Implemented now

- Django template UI, not React.
- Guest check-in sessions with six-hour expiry.
- QR start, OTP verify, guest details, ID upload, and waiting status.
- Reception dashboard, duplicate guest warnings, guest flag visibility, webcam live photo capture, approve/reject actions, and bed assignment.
- Property, floor, room, bed, guest, stay, document, live photo, booking, staff profile, and audit log models.
- Secure Django views for sensitive files instead of public media URLs.
- Image compression utilities and management commands.
- Phase 2 inventory, finance, operational reports, and sensitive file retention cleanup.
- Phase 3 integration scaffolds for OTA/channel reservations, WhatsApp-style notifications, dynamic pricing, and AI report insight drafts.

## Explicitly deferred

- DRF/JWT APIs.
- React frontend.
- AI OCR and face recognition.
- Live Booking.com/Zotel.ai API calls, production WhatsApp sending, PWA/offline support, Redis, Celery, and S3/R2 production storage.

## Useful commands

```bash
python3 manage.py check
python3 manage.py makemigrations
python3 manage.py migrate
python3 manage.py expire_checkins
python3 manage.py compress_guest_images
python3 manage.py delete_expired_guest_files
python3 manage.py runserver
```
