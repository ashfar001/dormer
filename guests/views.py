from io import BytesIO

from django.conf import settings
from django.contrib import messages
from django.core.files.base import ContentFile
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from datetime import timedelta

from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from audit.utils import log_action
from bookings.models import Booking
from properties.models import Property

from .c_form import validate_c_form_completeness
from .countries import PURPOSE_OF_VISIT_C_FORM_CHOICES
from .forms import (
    GuestDetailsForm,
    GuestDocumentForm,
    MobileForm,
    OTPForm,
    PassportVisaDocumentForm,
    TravelAddressForm,
    TravelPassportForm,
    TravelVisaForm,
)
from .image_utils import compress_image_field
from .models import DeskUploadLink, Guest, GuestCheckinSession, GuestDocument, GuestStay, GuestTravelDetail, document_type_for_id_type
from .otp_service import check_rate_limit, deliver_otp, generate_otp, set_otp, verify_otp
from .phones import same_number
from .passport_scan import check_passport_scan_rate_limit, extract_passport_data
from .services import throttled_expire_pending_sessions

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _session_from_request(request):
    session_pk = request.session.get('guest_checkin_session_pk')
    if not session_pk:
        return None
    return GuestCheckinSession.objects.filter(pk=session_pk).select_related('property', 'guest').first()


def qr_start(request, property_code):
    throttled_expire_pending_sessions()
    property_obj = get_object_or_404(Property, code=property_code, is_active=True)
    form = MobileForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        mobile_number = form.cleaned_data['mobile_number']

        # Rate limit check
        allowed, rate_error = check_rate_limit(mobile_number)
        if not allowed:
            messages.error(request, rate_error)
            return render(request, 'guests/qr_start.html', {
                'form': form,
                'property': property_obj,
                'show_mobile_step': True,
            })

        otp_code = generate_otp()
        now = timezone.now()

        session = GuestCheckinSession.objects.pending().filter(
            property=property_obj,
            mobile_number=mobile_number,
            expires_at__gt=now,
        ).first()
        if session is None:
            session = GuestCheckinSession(mobile_number=mobile_number, property=property_obj, expires_at=GuestCheckinSession.new_expiry())
            set_otp(session, otp_code, now)
            session.save()
        else:
            set_otp(session, otp_code, now)
            session.expires_at = GuestCheckinSession.new_expiry()
            session.save(update_fields=['otp_code', 'otp_created_at', 'otp_attempts', 'expires_at', 'updated_at'])

        request.session['guest_checkin_session_pk'] = session.pk
        if settings.DEBUG:
            request.session['dev_otp_plaintext'] = otp_code
        deliver_otp(mobile_number, otp_code, property_obj)
        log_action(request, 'guest.otp_sent', obj=session, property=property_obj)
        return redirect('guests:otp')
    return render(request, 'guests/qr_start.html', {
        'form': form,
        'property': property_obj,
        'show_mobile_step': request.method == 'POST' or request.GET.get('start') == '1',
    })


def guest_otp(request):
    session = _session_from_request(request)
    if not session:
        messages.error(request, 'Please start from the property QR link.')
        return redirect('core:home')

    form = OTPForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        success, error_msg = verify_otp(session, form.cleaned_data['otp_code'])
        if success:
            log_action(request, 'guest.otp_verified', obj=session, property=session.property)
            return redirect('guests:details')
        messages.error(request, error_msg)

    # Build context — dev OTP only when DEBUG is on
    ctx = {'form': form, 'session': session}
    if settings.DEBUG:
        session.refresh_from_db()
        ctx['dev_otp'] = request.session.get('dev_otp_plaintext', settings.OTP_DEV_SHORTCUT)
        ctx['dev_mobile'] = session.mobile_number
        if session.otp_created_at:
            expiry_seconds = getattr(settings, 'OTP_EXPIRY_SECONDS', 300)
            remaining = (session.otp_created_at + timedelta(seconds=expiry_seconds) - timezone.now()).total_seconds()
            ctx['dev_otp_remaining'] = max(int(remaining), 0)
        else:
            ctx['dev_otp_remaining'] = 0

    return render(request, 'guests/otp.html', ctx)


@require_POST
def resend_otp(request):
    """JSON endpoint to resend OTP without a full page reload."""
    session = _session_from_request(request)
    if not session:
        return JsonResponse({'ok': False, 'error': 'No active session.'}, status=400)

    # Rate limit
    allowed, rate_error = check_rate_limit(session.mobile_number)
    if not allowed:
        return JsonResponse({'ok': False, 'error': rate_error}, status=429)

    otp_code = generate_otp()
    now = timezone.now()
    set_otp(session, otp_code, now)
    session.save(update_fields=['otp_code', 'otp_created_at', 'otp_attempts', 'updated_at'])

    if settings.DEBUG:
        request.session['dev_otp_plaintext'] = otp_code
    deliver_otp(session.mobile_number, otp_code, session.property)
    log_action(request, 'guest.otp_resent', obj=session, property=session.property)

    data = {'ok': True}
    if settings.DEBUG:
        expiry_seconds = getattr(settings, 'OTP_EXPIRY_SECONDS', 300)
        data['dev_otp'] = otp_code
        data['dev_remaining'] = expiry_seconds

    return JsonResponse(data)


def guest_details(request):
    session = _session_from_request(request)
    if not session or not session.otp_verified:
        messages.error(request, 'Please verify OTP first.')
        return redirect('guests:otp')

    existing_guest = Guest.objects.filter(same_number(session.mobile_number)).order_by('-updated_at').first()
    id_refresh_required = bool(
        existing_guest
        and (
            not existing_guest.last_id_uploaded_at
            or existing_guest.last_id_uploaded_at < timezone.now() - timedelta(days=30)
        )
    )
    initial = {'mobile_number': session.mobile_number}
    if existing_guest:
        initial.update({
            'name': existing_guest.name,
            'email': existing_guest.email,
            'address': existing_guest.address,
            'nationality': existing_guest.nationality,
            'gender': existing_guest.gender,
            'id_type': existing_guest.id_type,
            'id_number': existing_guest.id_number,
        })
    # Someone who booked ahead shouldn't have to type their dates again.
    booked = Booking.objects.filter(
        same_number(session.mobile_number, 'guest__mobile_number'), property=session.property,
        status=Booking.Status.RESERVED, checkout_date__gt=timezone.localdate(),
    ).order_by('check_in_date').first()
    if booked:
        initial.update(check_in_date=booked.check_in_date, checkout_date=booked.checkout_date, guest_count=booked.guest_count)
    form = GuestDetailsForm(request.POST or None, initial=initial, require_id_number=False)
    if request.method == 'POST' and form.is_valid():
        # The QR flow always has an OTP-verified mobile on the session, even
        # if an international guest cleared the (optional for them) field.
        mobile_number = form.cleaned_data['mobile_number'] or session.mobile_number
        guest = Guest.objects.filter(
            same_number(mobile_number),
        ).order_by('-updated_at').first()
        guest_data = {
            'name': form.cleaned_data['name'],
            'mobile_number': mobile_number,
            'email': form.cleaned_data.get('email', ''),
            'address': form.cleaned_data['address'],
            'nationality': form.cleaned_data['nationality'],
            'gender': form.cleaned_data['gender'],
            'is_foreign_national': form.cleaned_data['nationality'] != 'India',
        }
        if form.cleaned_data.get('id_type'):
            guest_data['id_type'] = form.cleaned_data['id_type']
        if form.cleaned_data.get('id_number'):
            guest_data['id_number'] = form.cleaned_data['id_number']
        if guest:
            for field, value in guest_data.items():
                setattr(guest, field, value)
            guest.save()
        else:
            guest = Guest.objects.create(**guest_data)
        session.guest = guest
        session.mobile_number = guest.mobile_number
        session.status = GuestCheckinSession.Status.DETAILS_SUBMITTED
        session.progress = 'details_submitted'
        session.room_preference = form.cleaned_data.get('room_preference', '')
        session.verification_status = 'Details submitted'
        session.save(update_fields=['guest', 'mobile_number', 'status', 'progress', 'room_preference', 'verification_status', 'updated_at'])
        booking = Booking.objects.filter(
            same_number(guest.mobile_number, 'guest__mobile_number'),
            property=session.property,
            check_in_date=form.cleaned_data['check_in_date'],
            status=Booking.Status.RESERVED,
        ).order_by('-created_at').first()
        if booking:
            session.booking = booking
            session.booking_type = booking.booking_type
            session.save(update_fields=['booking', 'booking_type', 'updated_at'])
        GuestStay.objects.update_or_create(
            session=session,
            defaults={
                'guest': guest,
                'property': session.property,
                'booking': booking,
                'check_in_date': form.cleaned_data['check_in_date'],
                'checkout_date': form.cleaned_data['checkout_date'],
                'guest_count': form.cleaned_data['guest_count'],
                'purpose_of_visit': form.cleaned_data['purpose_of_visit'],
            },
        )
        log_action(request, 'guest.details_submitted', obj=guest, property=session.property)
        if guest.requires_c_form:
            return redirect('guests:travel_passport')
        return redirect('guests:id_upload')
    return render(request, 'guests/details.html', {
        'form': form,
        'session': session,
        'existing_guest': existing_guest,
        'id_refresh_required': id_refresh_required,
    })


def _require_foreign_session(request):
    """Shared guard for every travel/*, passport-scan, and review view.

    Returns (session, redirect_response). Exactly one is non-None.
    """
    session = _session_from_request(request)
    if not session or not session.guest:
        messages.error(request, 'Please submit guest details first.')
        return None, redirect('guests:details')
    if not session.guest.requires_c_form:
        return None, redirect('guests:id_upload')
    return session, None


def guest_travel_passport(request):
    session, bounce = _require_foreign_session(request)
    if bounce:
        return bounce
    stay = getattr(session, 'stay', None)
    if not stay:
        messages.error(request, 'Please submit guest details first.')
        return redirect('guests:details')

    existing_detail = GuestTravelDetail.objects.filter(guest=session.guest).order_by('-created_at').first()
    initial = {'date_of_birth': session.guest.date_of_birth}
    if existing_detail:
        initial.update({
            'passport_number': existing_detail.passport_number,
            'passport_place_of_issue': existing_detail.passport_place_of_issue,
            'passport_issue_date': existing_detail.passport_issue_date,
            'passport_expiry_date': existing_detail.passport_expiry_date,
        })
    form = TravelPassportForm(request.POST or None, initial=initial, stay=stay)
    if request.method == 'POST' and form.is_valid():
        session.guest.date_of_birth = form.cleaned_data['date_of_birth']
        session.guest.save(update_fields=['date_of_birth', 'updated_at'])
        GuestTravelDetail.objects.update_or_create(
            stay=stay,
            defaults={
                'guest': session.guest,
                'session': session,
                'property': session.property,
                'passport_number': form.cleaned_data['passport_number'],
                'passport_place_of_issue': form.cleaned_data['passport_place_of_issue'],
                'passport_issue_date': form.cleaned_data['passport_issue_date'],
                'passport_expiry_date': form.cleaned_data['passport_expiry_date'],
            },
        )
        return redirect('guests:travel_visa')
    scanned_document = session.documents.filter(document_type=GuestDocument.DocumentType.PASSPORT_BIO).exists()
    return render(request, 'guests/travel_passport.html', {'form': form, 'session': session, 'scanned_document': scanned_document})


@require_POST
def guest_passport_scan(request):
    """AJAX endpoint: extract passport fields from a photo via the configured
    AI provider. Guest-scoped only (no PK param) — see _session_from_request.
    Never blocks the flow: every failure returns a JSON error, never a 500,
    and the manual TravelPassportForm always remains usable regardless.
    """
    session = _session_from_request(request)
    if not session or not session.guest or not session.guest.requires_c_form:
        return JsonResponse({'success': False, 'error': 'Invalid session.'}, status=400)

    if not settings.PASSPORT_SCAN_ENABLED:
        return JsonResponse({'success': False, 'error': 'Passport scanning is currently unavailable.'})

    allowed, rate_error = check_passport_scan_rate_limit(session)
    if not allowed:
        return JsonResponse({'success': False, 'error': rate_error}, status=429)

    uploaded = request.FILES.get('image')
    if not uploaded:
        return JsonResponse({'success': False, 'error': 'No image received.'}, status=400)
    if uploaded.size > MAX_UPLOAD_BYTES:
        return JsonResponse({'success': False, 'error': 'Image is too large (max 10MB).'}, status=400)

    image_bytes = uploaded.read()
    try:
        image = Image.open(BytesIO(image_bytes))
        image.verify()
    except (UnidentifiedImageError, OSError):
        return JsonResponse({'success': False, 'error': 'That file does not look like a valid image.'}, status=400)

    result = extract_passport_data(image_bytes, getattr(uploaded, 'content_type', ''))

    document_id = None
    if result.success:
        document = GuestDocument(
            guest=session.guest,
            session=session,
            property=session.property,
            document_type=GuestDocument.DocumentType.PASSPORT_BIO,
            original_filename=uploaded.name,
            content_type=getattr(uploaded, 'content_type', ''),
            file_size=len(image_bytes),
        )
        document.file.save(uploaded.name, ContentFile(image_bytes), save=True)
        compress_image_field(document)
        document_id = document.pk

    # Field NAMES only — never values — go in the audit trail.
    log_action(request, 'guest.passport_scan_attempted', obj=session.guest, property=session.property, metadata={
        'success': result.success,
        'fields_extracted': sorted(name for name, extraction in result.fields.items() if extraction.value),
        'mrz_validated': result.mrz_validated,
    })

    if not result.success:
        return JsonResponse({'success': False, 'error': result.error})

    return JsonResponse({
        'success': True,
        'document_id': document_id,
        'fields': {
            name: {'value': extraction.value, 'confidence': extraction.confidence}
            for name, extraction in result.fields.items()
        },
    })


def guest_travel_visa(request):
    session, bounce = _require_foreign_session(request)
    if bounce:
        return bounce
    stay = getattr(session, 'stay', None)
    travel_detail = GuestTravelDetail.objects.filter(stay=stay).first() if stay else None
    if not travel_detail:
        messages.error(request, 'Please complete your passport details first.')
        return redirect('guests:travel_passport')

    form = TravelVisaForm(request.POST or None, instance=travel_detail, stay=stay)
    if request.method == 'POST' and form.is_valid():
        form.save()
        return redirect('guests:travel_address')
    return render(request, 'guests/travel_visa.html', {'form': form, 'session': session})


def guest_travel_address(request):
    session, bounce = _require_foreign_session(request)
    if bounce:
        return bounce
    stay = getattr(session, 'stay', None)
    travel_detail = GuestTravelDetail.objects.filter(stay=stay).first() if stay else None
    if not travel_detail or not travel_detail.visa_number:
        messages.error(request, 'Please complete your visa details first.')
        return redirect('guests:travel_visa')

    form = TravelAddressForm(request.POST or None, instance=travel_detail, stay=stay)
    if request.method == 'POST' and form.is_valid():
        form.save()
        purpose_value = form.cleaned_data.get('purpose_of_visit_c_form')
        if purpose_value:
            stay.purpose_of_visit = dict(PURPOSE_OF_VISIT_C_FORM_CHOICES).get(purpose_value, stay.purpose_of_visit)
            stay.save(update_fields=['purpose_of_visit'])
        return redirect('guests:id_upload')
    return render(request, 'guests/travel_address.html', {'form': form, 'session': session})


def guest_id_upload(request):
    session = _session_from_request(request)
    if not session or not session.guest:
        messages.error(request, 'Please submit guest details first.')
        return redirect('guests:details')
    if session.guest.requires_c_form:
        return _guest_id_upload_foreign(request, session)
    # The ID upload is optional — submitting this step without a file still
    # moves the check-in on to reception.
    is_post = request.method == 'POST'
    form = GuestDocumentForm(request.POST if is_post else None, request.FILES if is_post else None, require_file=False)
    if request.method == 'POST' and form.is_valid():
        uploaded = form.cleaned_data.get('file')
        if uploaded:
            _save_guest_document(request, session, uploaded, document_type_for_id_type(session.guest.id_type))
        session.status = GuestCheckinSession.Status.PENDING_RECEPTION
        session.progress = 'id_uploaded' if uploaded else 'id_skipped'
        session.verification_status = 'Pending receptionist verification'
        session.save(update_fields=['status', 'progress', 'verification_status', 'updated_at'])
        return redirect('guests:status')
    return render(request, 'guests/id_upload.html', {'form': form, 'session': session})


def _guest_id_upload_foreign(request, session):
    stay = getattr(session, 'stay', None)
    if not stay or not GuestTravelDetail.objects.filter(stay=stay).exists():
        messages.error(request, 'Please complete your travel details first.')
        return redirect('guests:travel_passport')

    has_passport_doc = session.documents.filter(document_type=GuestDocument.DocumentType.PASSPORT_BIO).exists()
    # Passport/visa page uploads are optional — only what was attached is saved.
    is_post = request.method == 'POST'
    form = PassportVisaDocumentForm(request.POST if is_post else None, request.FILES if is_post else None)
    if request.method == 'POST' and form.is_valid():
        if not has_passport_doc and form.cleaned_data.get('passport_file'):
            _save_guest_document(request, session, form.cleaned_data['passport_file'], GuestDocument.DocumentType.PASSPORT_BIO)
        if form.cleaned_data.get('visa_file'):
            _save_guest_document(request, session, form.cleaned_data['visa_file'], GuestDocument.DocumentType.VISA_PAGE)
        session.status = GuestCheckinSession.Status.DETAILS_SUBMITTED
        session.progress = 'documents_uploaded'
        session.verification_status = 'Documents uploaded — review pending'
        session.save(update_fields=['status', 'progress', 'verification_status', 'updated_at'])
        return redirect('guests:review')
    return render(request, 'guests/id_upload_foreign.html', {'form': form, 'session': session, 'has_passport_doc': has_passport_doc})


def _save_guest_document(request, session, uploaded, document_type):
    document = GuestDocument(
        guest=session.guest,
        session=session,
        property=session.property,
        document_type=document_type,
        original_filename=uploaded.name,
        content_type=getattr(uploaded, 'content_type', ''),
        file_size=uploaded.size,
    )
    document.file.save(uploaded.name, uploaded, save=True)
    compress_image_field(document)
    log_action(request, 'guest.id_uploaded', obj=document, property=session.property)
    return document


def desk_upload_capture(request, token):
    """The mobile page a receptionist's phone lands on after scanning the
    "Upload using Phone" QR from the check-in detail screen. Deliberately
    NOT session-cookie-scoped like the rest of this module (_session_from_request)
    — the phone is a different device than the one reception is signed
    into — so the DeskUploadLink token itself, checked for single use and
    a 5-minute expiry, is the entire authorization."""
    link = DeskUploadLink.objects.select_related('session__guest', 'session__property').filter(token=token).first()
    if not link or not link.is_usable or not link.session.guest:
        return render(request, 'guests/desk_upload_invalid.html', status=410)

    session = link.session
    if link.document_type == DeskUploadLink.PASSPORT_AND_VISA:
        return _desk_upload_capture_passport_visa(request, link)
    document_label = dict(GuestDocument.DocumentType.choices).get(link.document_type, 'ID proof')
    form = GuestDocumentForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        document = _save_guest_document(
            request, session, form.cleaned_data['file'],
            link.document_type or document_type_for_id_type(session.guest.id_type),
        )
        link.consumed_at = timezone.now()
        link.document = document
        link.save(update_fields=['consumed_at', 'document'])
        return render(request, 'guests/desk_upload_success.html', {'guest': session.guest, 'document_label': document_label})

    return render(request, 'guests/desk_upload_capture.html', {'form': form, 'guest': session.guest, 'document_label': document_label})


def _desk_upload_capture_passport_visa(request, link):
    """One QR for both foreign-guest documents: the phone page asks for the
    passport bio page first, then the visa page, and saves whichever were
    attached (either may be skipped, matching the optional desk upload)."""
    session = link.session
    is_post = request.method == 'POST'
    form = PassportVisaDocumentForm(request.POST if is_post else None, request.FILES if is_post else None)
    if is_post and form.is_valid():
        uploads = [
            (form.cleaned_data.get('passport_file'), GuestDocument.DocumentType.PASSPORT_BIO),
            (form.cleaned_data.get('visa_file'), GuestDocument.DocumentType.VISA_PAGE),
        ]
        saved = [_save_guest_document(request, session, uploaded, doc_type) for uploaded, doc_type in uploads if uploaded]
        if saved:
            link.consumed_at = timezone.now()
            link.document = saved[-1]
            link.save(update_fields=['consumed_at', 'document'])
            label = ' and '.join(document.get_document_type_display() for document in saved)
            return render(request, 'guests/desk_upload_success.html', {'guest': session.guest, 'document_label': label})
        form.add_error(None, 'Add a photo of the passport or the visa first.')
    return render(request, 'guests/desk_upload_capture.html', {
        'form': form, 'guest': session.guest, 'document_label': 'Passport & Visa', 'passport_and_visa': True,
    })


def guest_review(request):
    session, bounce = _require_foreign_session(request)
    if bounce:
        return bounce
    stay = getattr(session, 'stay', None)
    travel_detail = GuestTravelDetail.objects.filter(stay=stay).first() if stay else None

    is_complete, missing_fields = validate_c_form_completeness(session)

    if request.method == 'POST':
        is_complete, missing_fields = validate_c_form_completeness(session)
        if not is_complete:
            messages.error(request, 'Please complete the following before submitting: ' + ', '.join(missing_fields))
        else:
            session.status = GuestCheckinSession.Status.PENDING_RECEPTION
            session.progress = 'reviewed_and_submitted'
            session.verification_status = 'Pending receptionist verification'
            session.save(update_fields=['status', 'progress', 'verification_status', 'updated_at'])
            log_action(request, 'guest.c_form_data_submitted', obj=session.guest, property=session.property)
            return redirect('guests:status')

    return render(request, 'guests/review.html', {
        'session': session,
        'stay': stay,
        'travel_detail': travel_detail,
        'documents': session.documents.all(),
        'is_complete': is_complete,
        'missing_fields': missing_fields,
    })


def guest_status(request):
    session = _session_from_request(request)
    return render(request, 'guests/status.html', {'session': session})
