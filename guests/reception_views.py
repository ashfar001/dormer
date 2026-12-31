from collections import Counter
import base64
import copy
import uuid
from datetime import timedelta
from io import BytesIO
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Count, DurationField, ExpressionWrapper, F, Sum
from django.db.models import Q
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from PIL import Image, UnidentifiedImageError

from accounts.permissions import Role, is_global_admin, role_required, scope_queryset
from audit.utils import log_action
from bookings.models import Booking
from bookings.services import BOOKING_SOURCE_MAP
from core.dates import parse_day
from core.pagination import paginate
from finance.models import Payment
from inventory.models import GuestPurchase
from loyalty.services import spend_by_guest
from properties.availability import beds_now
from properties.calendar_views import json_error, read_beds_and_dates
from properties.models import Bed, Property, Room

from .billing import build_folio, stay_payments, stay_purchases
from .c_form import validate_c_form_completeness
from .countries import PURPOSE_OF_VISIT_C_FORM_CHOICES
from .desk import add_balances, desk_today, expected_arrivals, usual_prices, waiting_checkins
from .forms import (
    ApprovalForm,
    CheckoutForm,
    ExtendStayForm,
    GuestDetailsForm,
    GuestDocumentForm,
    PassportVisaDocumentForm,
    RejectForm,
    RoomChangeForm,
    StayNoteForm,
    StayPaymentForm,
    TravelAddressForm,
    TravelPassportForm,
    TravelVisaForm,
)
from . import whatsapp
from .image_utils import compress_image_field
from .models import DeskUploadLink, Guest, GuestCheckinSession, GuestDocument, GuestFlag, GuestLivePhoto, GuestStay, GuestTravelDetail, document_type_for_id_type, ticket_q
from .phones import same_number
from .services import approve_checkin, change_room, checkout_stay, extend_stay, reject_checkin, take_stay_payment, throttled_expire_pending_sessions
# Reused as-is from the guest-facing (QR) upload step — see its docstring in
# guests/views.py. Desk check-in documents (passport/visa page images) must
# be saved identically so validate_c_form_completeness can't tell them apart.
from .views import _save_guest_document

RECEPTION_ROLES = (Role.RECEPTIONIST,)


def _qr_data_uri(payload):
    try:
        import qrcode
    except ImportError:
        return ''

    buffer = BytesIO()
    image = qrcode.make(payload)
    image.save(buffer, format='PNG')
    return f'data:image/png;base64,{base64.b64encode(buffer.getvalue()).decode("ascii")}'


def _scoped_sessions(request):
    return scope_queryset(request, GuestCheckinSession.objects.select_related('guest', 'property').pending())


def _scoped_guests(request):
    """Guests are global records; staff only see guests tied to their property."""
    queryset = Guest.objects.all()
    active = getattr(request, 'active_property', None)
    if active is None and is_global_admin(request.user):
        return queryset
    return queryset.filter(
        Q(stays__property=active) | Q(checkin_sessions__property=active) | Q(bookings__property=active)
    ).distinct()


# ── Desk / Reception check-in ────────────────────────────────────────────
#
# Fallback to the QR self-check-in for guests who can't complete it
# themselves (no phone signal, OTP not arriving, can't use the camera,
# etc). Deliberately built on the *same* pipeline the QR flow already
# uses — GuestCheckinSession -> GuestStay -> GuestDocument/GuestLivePhoto
# -> services.approve_checkin — rather than a parallel one:
#
#   start_desk_checkin      search/select/create the Guest
#   desk_checkin_details    GuestDetailsForm (same form the QR flow uses)
#                           creates the session + stay, marked
#                           checkin_source=RECEPTION_DESK
#   desk_checkin_travel     foreign guests only; same forms the QR
#                           passport/visa/address wizard uses, combined
#                           onto one page since staff enter it in one sitting
#
# From there the flow rejoins the existing reception:checkin_detail page
# untouched — its document upload, live-photo capture, approve, and reject
# actions already work off any session regardless of how it started.


def redirect_to_bed(session):
    """The check-in page with its last step, choosing the bed, already open."""
    return redirect(f'{reverse("reception:checkin_detail", args=[session.pk])}?bed=1')


def _find_guests(request, query):
    """Guests of this property by name, number (however it is typed), ticket, email or ID."""
    return _scoped_guests(request).filter(
        Q(name__icontains=query) | ticket_q(query) | Q(mobile_number__icontains=query) | same_number(query)
        | Q(email__icontains=query) | Q(id_number__icontains=query))


@role_required(*RECEPTION_ROLES, require_property=True)
def start_desk_checkin(request):
    """Who is standing at the desk? Expected guests are listed at once; typing
    looks through everybody (the page fetches itself with ``?q=``)."""
    query = request.GET.get('q', '').strip()
    today = timezone.localdate()
    context = {'query': query, 'today': today, 'guests': Guest.objects.none()}
    if query:
        context['guests'] = _find_guests(request, query).annotate(
            stay_count=Count('stays', distinct=True)).order_by('name')[:20]
        booking_filter = Q(guest__name__icontains=query) | Q(guest__mobile_number__icontains=query) | same_number(query, 'guest__mobile_number')
        if query.isdigit():
            booking_filter |= Q(pk=int(query))
        context['reserved_bookings'] = scope_queryset(request, Booking.objects.select_related('guest')).filter(
            booking_filter, status=Booking.Status.RESERVED, guest__isnull=False, checkout_date__gt=today,
        ).prefetch_related('beds__room').order_by('check_in_date')[:10]
        # What was typed is the first thing the new-guest form would ask for.
        is_number = not any(char.isalpha() for char in query)
        context['new_guest_query'] = urlencode({'mobile' if is_number else 'name': query})
    else:
        context['reserved_bookings'] = expected_arrivals(request)[:20]
        context['waiting'] = waiting_checkins(request).select_related('guest')[:10]
    return render(request, 'reception/desk_checkin_search.html', context)


@role_required(*RECEPTION_ROLES, require_property=True)
@require_GET
def guest_lookup(request):
    """Known guests while a name or number is being typed on the booking form."""
    query = request.GET.get('q', '').strip()
    if len(query) < 3:
        return JsonResponse({'guests': []})
    return JsonResponse({'guests': [
        {'id': guest.pk, 'name': guest.name, 'mobile': guest.mobile_number, 'gender': guest.gender}
        for guest in _find_guests(request, query).order_by('name')[:6]
    ]})


@role_required(*RECEPTION_ROLES, require_property=True)
def desk_checkin_details(request):
    property_obj = request.active_property
    booking = None
    existing_guest = None
    booking_id = request.GET.get('booking_id') or request.POST.get('booking_id')
    guest_id = request.GET.get('guest_id') or request.POST.get('guest_id')
    if booking_id:
        booking = get_object_or_404(
            scope_queryset(request, Booking.objects.select_related('guest')),
            pk=booking_id, status=Booking.Status.RESERVED,
        )
        existing_guest = booking.guest
    elif guest_id:
        # With "All properties" chosen, any guest on the register can be checked in here.
        guests = Guest.objects.all() if is_global_admin(request.user) else _scoped_guests(request)
        existing_guest = get_object_or_404(guests, pk=guest_id)

    initial = {
        'check_in_date': timezone.localdate(),
        'checkout_date': timezone.localdate() + timedelta(days=1),
        'name': request.GET.get('name', ''),
        'mobile_number': request.GET.get('mobile', ''),
    }
    if existing_guest:
        initial.update({
            'name': existing_guest.name,
            'mobile_number': existing_guest.mobile_number,
            'email': existing_guest.email,
            'address': existing_guest.address,
            'nationality': existing_guest.nationality,
            'gender': existing_guest.gender,
            'id_type': existing_guest.id_type,
            'id_number': existing_guest.id_number,
        })
    if booking:
        initial.update({
            'check_in_date': booking.check_in_date,
            'checkout_date': booking.checkout_date,
            'guest_count': booking.guest_count,
        })

    form = GuestDetailsForm(request.POST or None, initial=initial, require_id_number=False)
    if request.method == 'POST' and form.is_valid():
        # Identical find-or-update-or-create logic to guests.views.guest_details
        # — a returning guest's profile is reused and refreshed, never
        # silently duplicated, exactly as the QR flow already behaves.
        # An international guest may have no mobile number — match those on
        # email instead, so blank mobiles never merge two different guests.
        mobile = form.cleaned_data['mobile_number']
        if mobile and not form.cleaned_data['id_number']:
            guest_lookup = {'pk__in': []}  # families share a number: see same_person below
        elif mobile:
            guest_lookup = {'mobile_number': mobile, 'id_number': form.cleaned_data['id_number']}
        else:
            guest_lookup = {'mobile_number': '', 'email__iexact': form.cleaned_data['email']}
        # The guest picked on the search page stays that guest, also when their
        # number changes or an ID is added now.
        guest = existing_guest or Guest.objects.filter(**guest_lookup).order_by('-updated_at').first()
        if guest is None and mobile:
            # Same number and name, only the ID differs or was never written down.
            typed_id = form.cleaned_data['id_number']
            same_person = Guest.objects.filter(same_number(mobile), name__iexact=form.cleaned_data['name'].strip())
            if typed_id:
                same_person = same_person.filter(id_number='')
            guest = same_person.order_by('-updated_at').first()
            if guest and not typed_id:
                form.cleaned_data['id_type'], form.cleaned_data['id_number'] = guest.id_type or form.cleaned_data['id_type'], guest.id_number
        guest_data = {
            'name': form.cleaned_data['name'],
            'mobile_number': form.cleaned_data['mobile_number'],
            'email': form.cleaned_data.get('email', ''),
            'address': form.cleaned_data['address'],
            'nationality': form.cleaned_data['nationality'],
            'gender': form.cleaned_data['gender'],
            'id_type': form.cleaned_data['id_type'],
            'id_number': form.cleaned_data['id_number'],
            'is_foreign_national': form.cleaned_data['nationality'] != 'India',
        }
        if guest:
            for field, value in guest_data.items():
                setattr(guest, field, value)
            guest.save()
        else:
            guest = Guest.objects.create(**guest_data)

        # Domestic guests go straight to the pending-reception queue: the
        # QR flow's own guest_id_upload() does the same once the (optional)
        # ID upload step is submitted, and ID documents / live photos are
        # optional for approval (see services.approve_checkin), so nothing
        # is bypassed by setting it early here. Foreign guests stay at
        # DETAILS_SUBMITTED until desk_checkin_travel below records
        # complete Form C data, matching validate_c_form_completeness.
        initial_status = (
            GuestCheckinSession.Status.DETAILS_SUBMITTED if guest.requires_c_form
            else GuestCheckinSession.Status.PENDING_RECEPTION
        )
        session = GuestCheckinSession.objects.create(
            mobile_number=guest.mobile_number,
            property=property_obj,
            guest=guest,
            expires_at=GuestCheckinSession.new_expiry(),
            status=initial_status,
            progress='details_submitted',
            verification_status=(
                'Details submitted at reception desk' if guest.requires_c_form
                else 'Pending receptionist verification'
            ),
            # No OTP round-trip for a desk check-in — the receptionist is
            # verifying the guest's identity against their ID document in
            # person instead, which is at least as strong a check.
            otp_verified=True,
            checkin_source=GuestCheckinSession.CheckinSource.RECEPTION_DESK,
            created_by=request.user,
            room_preference=form.cleaned_data.get('room_preference', ''),
        )
        matched_booking = booking or Booking.objects.filter(
            property=property_obj,
            guest=guest,
            check_in_date=form.cleaned_data['check_in_date'],
            status=Booking.Status.RESERVED,
        ).order_by('-created_at').first()
        if matched_booking:
            session.booking = matched_booking
            session.booking_type = matched_booking.booking_type
            session.room_price = matched_booking.price
            session.booking_source = BOOKING_SOURCE_MAP.get(matched_booking.booking_type, 'other')
            if session.booking_source == 'other':
                session.booking_source_other = matched_booking.get_booking_type_display()
            session.save(update_fields=[
                'booking', 'booking_type', 'room_price', 'booking_source', 'booking_source_other', 'updated_at'])
            if matched_booking.guest_id is None:
                matched_booking.guest = guest
                matched_booking.save(update_fields=['guest'])

        stay = GuestStay.objects.create(
            session=session,
            guest=guest,
            property=property_obj,
            booking=matched_booking,
            check_in_date=form.cleaned_data['check_in_date'],
            checkout_date=form.cleaned_data['checkout_date'],
            guest_count=form.cleaned_data['guest_count'],
            purpose_of_visit=form.cleaned_data['purpose_of_visit'],
            checkin_source=GuestCheckinSession.CheckinSource.RECEPTION_DESK,
        )

        log_action(request, 'checkin.desk_initiated', obj=stay, property=property_obj, metadata={
            'guest_id': guest.pk,
            'session_id': session.pk,
            'existing_guest': existing_guest is not None,
        })
        log_action(request, 'guest.details_submitted', obj=guest, property=property_obj, metadata={'source': 'reception_desk'})

        if guest.requires_c_form:
            return redirect('reception:desk_checkin_travel', pk=session.pk)
        return redirect_to_bed(session)

    return render(request, 'reception/desk_checkin_details.html', {
        'form': form,
        'existing_guest': existing_guest,
        'booking': booking,
    })


@role_required(*RECEPTION_ROLES, require_property=True)
def desk_checkin_travel(request, pk):
    """Foreign-guest passport/visa/address + document upload, combined onto
    one page. Reuses the exact same form classes and validation as the
    guest-facing travel_passport/travel_visa/travel_address/id_upload
    wizard steps (guests/views.py) — just gathered into a single desk
    submission instead of four mobile screens, since staff fill this in
    from the physical passport in one sitting rather than typing on a phone.
    """
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    if not session.guest or not session.guest.requires_c_form:
        messages.error(request, 'This check-in does not require foreign guest travel details.')
        return redirect('reception:checkin_detail', pk=session.pk)
    stay = getattr(session, 'stay', None)
    if not stay:
        messages.error(request, 'Submit guest details before entering travel details.')
        return redirect('reception:start_desk_checkin')

    existing_detail = GuestTravelDetail.objects.filter(stay=stay).first()
    has_passport_doc = session.documents.filter(document_type=GuestDocument.DocumentType.PASSPORT_BIO).exists()
    has_visa_doc = session.documents.filter(document_type=GuestDocument.DocumentType.VISA_PAGE).exists()

    passport_initial = {'date_of_birth': session.guest.date_of_birth}
    if existing_detail:
        passport_initial.update({
            'passport_number': existing_detail.passport_number,
            'passport_place_of_issue': existing_detail.passport_place_of_issue,
            'passport_issue_date': existing_detail.passport_issue_date,
            'passport_expiry_date': existing_detail.passport_expiry_date,
        })

    is_post = request.method == 'POST'
    data = request.POST if is_post else None
    files = request.FILES if is_post else None
    passport_form = TravelPassportForm(data, initial=passport_initial, stay=stay, prefix='passport')
    visa_form = TravelVisaForm(data, instance=existing_detail, stay=stay, prefix='visa')
    address_form = TravelAddressForm(data, instance=existing_detail, stay=stay, prefix='address')
    document_form = PassportVisaDocumentForm(data, files, prefix='documents')

    if is_post and passport_form.is_valid() and visa_form.is_valid() and address_form.is_valid() and document_form.is_valid():
        session.guest.date_of_birth = passport_form.cleaned_data['date_of_birth']
        session.guest.save(update_fields=['date_of_birth', 'updated_at'])

        GuestTravelDetail.objects.update_or_create(
            stay=stay,
            defaults={
                'guest': session.guest,
                'session': session,
                'property': session.property,
                'passport_number': passport_form.cleaned_data['passport_number'],
                'passport_place_of_issue': passport_form.cleaned_data['passport_place_of_issue'],
                'passport_issue_date': passport_form.cleaned_data['passport_issue_date'],
                'passport_expiry_date': passport_form.cleaned_data['passport_expiry_date'],
                'visa_number': visa_form.cleaned_data['visa_number'],
                'visa_issue_date': visa_form.cleaned_data['visa_issue_date'],
                'visa_expiry_date': visa_form.cleaned_data['visa_expiry_date'],
                'visa_type': visa_form.cleaned_data['visa_type'],
                'visa_place_of_issue': visa_form.cleaned_data['visa_place_of_issue'],
                'india_reference_address': address_form.cleaned_data['india_reference_address'],
                'arrived_from': address_form.cleaned_data['arrived_from'],
                'date_of_arrival_in_india': address_form.cleaned_data['date_of_arrival_in_india'],
                'employed_in_india': address_form.cleaned_data['employed_in_india'],
                'purpose_of_visit_c_form': address_form.cleaned_data['purpose_of_visit_c_form'],
                'next_destination': address_form.cleaned_data['next_destination'],
            },
        )
        purpose_value = address_form.cleaned_data.get('purpose_of_visit_c_form')
        if purpose_value:
            stay.purpose_of_visit = dict(PURPOSE_OF_VISIT_C_FORM_CHOICES).get(purpose_value, stay.purpose_of_visit)
            stay.save(update_fields=['purpose_of_visit'])

        if not has_passport_doc and document_form.cleaned_data.get('passport_file'):
            _save_guest_document(request, session, document_form.cleaned_data['passport_file'], GuestDocument.DocumentType.PASSPORT_BIO)
        if document_form.cleaned_data.get('visa_file'):
            _save_guest_document(request, session, document_form.cleaned_data['visa_file'], GuestDocument.DocumentType.VISA_PAGE)

        log_action(request, 'guest.c_form_data_submitted', obj=session.guest, property=session.property, metadata={'source': 'reception_desk'})

        is_complete, missing_fields = validate_c_form_completeness(session)
        if is_complete:
            session.status = GuestCheckinSession.Status.PENDING_RECEPTION
            session.progress = 'reviewed_and_submitted'
            session.verification_status = 'Pending receptionist verification'
            session.save(update_fields=['status', 'progress', 'verification_status', 'updated_at'])
            messages.success(request, 'Travel details saved. Approve to complete check-in.')
        else:
            messages.warning(request, 'Saved, but still missing: ' + ', '.join(missing_fields))
        return redirect_to_bed(session)

    is_complete, missing_fields = validate_c_form_completeness(session)
    return render(request, 'reception/desk_checkin_travel.html', {
        'session': session,
        'stay': stay,
        'passport_form': passport_form,
        'visa_form': visa_form,
        'address_form': address_form,
        'document_form': document_form,
        'has_passport_doc': has_passport_doc,
        'has_visa_doc': has_visa_doc,
        'is_complete': is_complete,
        'missing_fields': missing_fields,
    })


@role_required(*RECEPTION_ROLES, require_property=True)
def desk_qr(request):
    property_obj = request.active_property
    guest_url = request.build_absolute_uri(f'/qr/{property_obj.code}/') if property_obj else ''
    context = {
        'property': property_obj,
        'guest_url': guest_url,
        'qr_data_uri': _qr_data_uri(guest_url) if guest_url else '',
    }
    return render(request, 'reception/desk_qr.html', context)


@role_required(*RECEPTION_ROLES)
def dashboard(request):
    throttled_expire_pending_sessions()
    beds = scope_queryset(request, Bed.objects.select_related('room'), field='room__property')
    stays = _scoped_stays(request)
    today = timezone.localdate()
    now = beds_now(beds)
    bed_counts = Counter(now.values())
    shown_beds = list(beds[:120])
    for bed in shown_beds:
        bed.status = now[bed.pk]  # for the page only, never saved

    recent_checkouts = stays.filter(
        status=GuestStay.Status.CHECKED_OUT,
    ).order_by('-checked_out_at')[:5]

    context = {
        'desk': desk_today(request),
        'beds': shown_beds,
        'today_checkins': stays.filter(check_in_date=today, status__in=GuestStay.COUNTED_STATUSES).count(),
        'current_guests': stays.filter(status=GuestStay.Status.APPROVED).count(),
        'occupied_beds_count': bed_counts.get(Bed.Status.OCCUPIED, 0),
        'available_beds_count': bed_counts.get(Bed.Status.AVAILABLE, 0),
        'cleaning_beds_count': bed_counts.get(Bed.Status.CLEANING, 0),
        'recent_checkouts': recent_checkouts,
    }
    total_beds = sum(bed_counts.values())
    context['occupancy_percent'] = round((context['occupied_beds_count'] / total_beds) * 100) if total_beds else 0
    context['total_beds'] = total_beds
    return render(request, 'reception/dashboard.html', context)


@role_required(*RECEPTION_ROLES)
def queue_status(request):
    throttled_expire_pending_sessions()
    sessions = _scoped_sessions(request).filter(status=GuestCheckinSession.Status.PENDING_RECEPTION)
    beds = scope_queryset(request, Bed.objects.select_related('room'), field='room__property')
    bed_counts = Counter(beds_now(beds).values())
    return JsonResponse({
        'pending_count': sessions.count(),
        'available_beds_count': bed_counts.get(Bed.Status.AVAILABLE, 0),
        'occupied_beds_count': bed_counts.get(Bed.Status.OCCUPIED, 0),
        'cleaning_beds_count': bed_counts.get(Bed.Status.CLEANING, 0),
        'latest_sessions': [
            {
                'guest': session.guest.name if session.guest else 'Guest pending',
                'mobile': session.mobile_number,
                'submitted': timezone.localtime(session.created_at).strftime('%H:%M'),
                'status': session.verification_status,
            }
            for session in sessions[:5]
        ],
    })


def _map_dates(stay):
    """Dates a bed is needed for: from today (or arrival) until checkout."""
    today = timezone.localdate()
    if stay is None:
        return today, today + timedelta(days=1)
    start = max(stay.check_in_date, today)
    return start, max(stay.checkout_date, start + timedelta(days=1))


@role_required(*RECEPTION_ROLES)
def checkin_detail(request, pk):
    session = _scoped_sessions(request).filter(pk=pk).first()
    if session is None:
        # An old link or a second tab: say what became of it, not "page not found".
        decided = get_object_or_404(
            scope_queryset(request, GuestCheckinSession.objects.select_related('stay')), pk=pk)
        stay = getattr(decided, 'stay', None)
        messages.info(request, f'This check-in is already {decided.get_status_display().lower()}.')
        if stay and stay.status in GuestStay.COUNTED_STATUSES:
            return redirect('reception:stay_detail', pk=stay.pk)
        return redirect('reception:dashboard')
    # Only match on values that are actually filled in — a blank mobile or ID
    # number must not flag every other guest with the same blank as a duplicate.
    duplicate_filter = Q(pk__in=[])
    if session.mobile_number:
        duplicate_filter |= same_number(session.mobile_number)
    if getattr(session.guest, 'id_number', ''):
        duplicate_filter |= Q(id_number=session.guest.id_number)
    duplicate_guests = Guest.objects.filter(duplicate_filter).exclude(pk=getattr(session.guest, 'pk', None))
    active_flags = session.guest.flags.filter(is_active=True) if session.guest else []
    risk_score = min(100, duplicate_guests.count() * 30 + active_flags.count() * 45 + (0 if session.live_photos.exists() else 15))
    risk_label = 'High' if risk_score >= 60 else 'Review' if risk_score >= 20 else 'Low'
    stay = getattr(session, 'stay', None)
    from integrations.services import suggest_rate
    suggested_rate = suggest_rate(
        session.property,
        timezone.localdate(),
        room_gender=session.guest.gender if session.guest else '',
    )
    # What was filled in when the approval was refused (see approve).
    retry = request.session.pop(f'approve-{session.pk}', None)
    approval_form = ApprovalForm(
        property=session.property,
        guest=session.guest,
        guest_count=stay.guest_count if stay else 1,
        initial={
            'booking_source': session.booking_source,
            'booking_source_other': session.booking_source_other,
            'room_price': session.room_price if session.room_price is not None else suggested_rate,
            **(retry or {}),
        },
    )
    reject_form = RejectForm(auto_id='reject_%s')
    document_form = GuestDocumentForm()
    map_start, map_end = _map_dates(stay)
    c_form_complete, c_form_missing = (True, []) if not session.guest or not session.guest.requires_c_form else validate_c_form_completeness(session)
    return render(request, 'reception/checkin_detail.html', {
        'session': session,
        'stay': stay,
        'documents': session.documents.all(),
        'can_delete_documents': session.status not in (GuestCheckinSession.Status.APPROVED, GuestCheckinSession.Status.REJECTED),
        'live_photos': session.live_photos.all(),
        'duplicate_guests': duplicate_guests,
        'active_flags': active_flags,
        'risk_score': risk_score,
        'risk_label': risk_label,
        'approval_form': approval_form,
        'reject_form': reject_form,
        'document_form': document_form,
        'suggested_rate': suggested_rate,
        'c_form_complete': c_form_complete,
        'c_form_missing': c_form_missing,
        # Straight to the bed, unless something about this guest has to be read first.
        'open_bed': bool(stay and session.status in (GuestCheckinSession.Status.ID_UPLOADED, GuestCheckinSession.Status.PENDING_RECEPTION)
                         and c_form_complete and (retry or (request.GET.get('bed') and not active_flags))),
        'approval_problem': retry['problem'] if retry else '',
        'usual_prices': usual_prices(session.property),
        'preselected_bed_ids': (
            [int(pk) for pk in [retry['bed'], *retry['extra_beds']] if pk.isdigit()] if retry
            else list(session.booking.beds.values_list('pk', flat=True)) if session.booking else []),
        'map_start': map_start,
        'map_end': map_end,
    })


@role_required(*RECEPTION_ROLES)
@require_POST
def upload_document(request, pk):
    """Desk-side ID capture — for check-ins started from a booking (or as a
    second document) where the guest never went through the self-service
    upload step on their own device."""
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    if not session.guest:
        messages.error(request, 'Add guest details before uploading a document.')
        return redirect('reception:checkin_detail', pk=session.pk)
    form = GuestDocumentForm(request.POST, request.FILES)
    if form.is_valid():
        uploaded = form.cleaned_data['file']
        document = form.save(commit=False)
        document.guest = session.guest
        document.session = session
        document.property = session.property
        document.document_type = document_type_for_id_type(session.guest.id_type)
        document.original_filename = uploaded.name
        document.content_type = getattr(uploaded, 'content_type', '')
        document.file_size = uploaded.size
        document.save()
        compress_image_field(document)
        log_action(request, 'guest.id_uploaded', obj=document, property=session.property, metadata={'source': 'reception'})
        messages.success(request, 'Document uploaded.')
    else:
        file_errors = form.errors.get('file')
        detail = ' '.join(file_errors) if file_errors else 'Upload a jpg, png, webp, or pdf file.'
        messages.error(request, f'Document not uploaded: {detail}')
    return redirect('reception:checkin_detail', pk=session.pk)


# Document types the travel-details screen may request a phone QR for; any
# other value falls back to the plain "ID proof" link.
PHONE_UPLOAD_DOCUMENT_TYPES = {
    GuestDocument.DocumentType.PASSPORT_BIO,
    GuestDocument.DocumentType.VISA_PAGE,
    DeskUploadLink.PASSPORT_AND_VISA,
}


@role_required(*RECEPTION_ROLES)
@require_POST
def delete_document(request, pk, document_pk):
    """Remove a wrongly uploaded document from a check-in that is still
    being verified. Once the check-in is approved/rejected the document is
    part of the stay record and only leaves via the retention purge."""
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    document = get_object_or_404(session.documents, pk=document_pk)
    if session.status in (GuestCheckinSession.Status.APPROVED, GuestCheckinSession.Status.REJECTED):
        messages.error(request, 'Documents can no longer be deleted from this check-in.')
        return redirect('reception:checkin_detail', pk=session.pk)
    log_action(request, 'guest.document_deleted', obj=document, property=session.property, metadata={
        'document_type': document.document_type,
        'original_filename': document.original_filename,
    })
    document.file.delete(save=False)
    document.delete()
    messages.success(request, 'Document deleted.')
    return redirect('reception:checkin_detail', pk=session.pk)


@role_required(*RECEPTION_ROLES)
@require_POST
def start_phone_upload(request, pk):
    """Issue a fresh single-use QR for the "Upload using Phone" flow —
    called when the modal opens, not on page load, so an un-scanned code
    never sits around longer than the modal is on screen."""
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    if not session.guest:
        return JsonResponse({'ok': False, 'error': 'Add guest details before generating a QR code.'}, status=400)
    # Only one live code per guest — force-expire any still-open link so an
    # old, already-displayed QR can't be scanned in after a new one issues.
    DeskUploadLink.objects.filter(session=session, consumed_at__isnull=True).update(expires_at=timezone.now())
    document_type = request.POST.get('document_type', '')
    if document_type not in PHONE_UPLOAD_DOCUMENT_TYPES:
        document_type = ''
    link = DeskUploadLink.objects.create(
        session=session, expires_at=DeskUploadLink.new_expiry(), document_type=document_type,
    )
    capture_url = request.build_absolute_uri(reverse('desk_upload:capture', args=[link.token]))
    return JsonResponse({
        'ok': True,
        'qr_data_uri': _qr_data_uri(capture_url),
        'token': str(link.token),
        'expires_in': DeskUploadLink.EXPIRY_MINUTES * 60,
        'guest_name': session.guest.name,
    })


@role_required(*RECEPTION_ROLES)
def phone_upload_status(request, pk):
    """Polled by the QR modal to detect the phone's upload without a
    manual page refresh."""
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    link = DeskUploadLink.objects.filter(session=session, token=request.GET.get('token')).first()
    if not link:
        return JsonResponse({'ok': False, 'error': 'Unknown upload link.'}, status=404)
    if link.consumed_at and link.document_id:
        return JsonResponse({
            'ok': True,
            'uploaded': True,
            'has_passport_doc': session.documents.filter(document_type=GuestDocument.DocumentType.PASSPORT_BIO).exists(),
            'has_visa_doc': session.documents.filter(document_type=GuestDocument.DocumentType.VISA_PAGE).exists(),
        })
    return JsonResponse({'ok': True, 'uploaded': False, 'expired': not link.is_usable})


LIVE_PHOTO_MAX_BYTES = 8 * 1024 * 1024  # 8MB, matches the guest ID upload cap


@role_required(*RECEPTION_ROLES)
@require_POST
def capture_live_photo(request, pk):
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    image_data = request.POST.get('image_data', '')
    if not image_data.startswith('data:image/'):
        return JsonResponse({'ok': False, 'error': 'Invalid image data.'}, status=400)
    header, _, encoded = image_data.partition(',')
    if not encoded:
        return JsonResponse({'ok': False, 'error': 'Invalid image payload.'}, status=400)
    # Base64 inflates size by ~4/3; reject oversized payloads before decoding.
    if len(encoded) > LIVE_PHOTO_MAX_BYTES * 4 // 3:
        return JsonResponse({'ok': False, 'error': 'Photo is too large.'}, status=400)
    try:
        binary = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        return JsonResponse({'ok': False, 'error': 'Invalid image payload.'}, status=400)
    if len(binary) > LIVE_PHOTO_MAX_BYTES:
        return JsonResponse({'ok': False, 'error': 'Photo is too large.'}, status=400)
    try:
        image = Image.open(BytesIO(binary))
        image.verify()
    except (UnidentifiedImageError, OSError):
        return JsonResponse({'ok': False, 'error': 'File is not a valid image.'}, status=400)

    photo = GuestLivePhoto(
        guest=session.guest,
        session=session,
        stay=getattr(session, 'stay', None),
        property=session.property,
        captured_by=request.user,
        original_filename='webcam.jpg',
        file_size=len(binary),
    )
    photo.file.save(f'webcam_{uuid.uuid4()}.jpg', ContentFile(binary), save=True)
    compress_image_field(photo)
    log_action(request, 'guest.live_photo_captured', obj=photo, property=session.property)
    return JsonResponse({'ok': True})


@role_required(*RECEPTION_ROLES)
@require_POST
def approve(request, pk):
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    stay = getattr(session, 'stay', None)
    form = ApprovalForm(request.POST, property=session.property, guest=session.guest, guest_count=stay.guest_count if stay else 1)
    if form.is_valid():
        try:
            approve_checkin(
                session,
                form.cleaned_data['bed'].pk,
                request.user,
                form.cleaned_data['notes'],
                request,
                form.cleaned_data['payment_status'],
                form.cleaned_data['booking_source'],
                form.cleaned_data['booking_source_other'],
                form.cleaned_data['room_price'],
                extra_bed_ids=[bed.pk for bed in form.cleaned_data.get('extra_beds', [])],
                amount_paid=form.cleaned_data.get('amount_paid'),
                payment_method=form.cleaned_data.get('payment_method'),
            )
            beds = ', '.join(f'{bed.room.name} / {bed.label}' for bed in [form.cleaned_data['bed'], *form.cleaned_data['extra_beds']])
            messages.success(request, f'{session.guest.name} is checked in: {beds}.')
            return redirect('reception:dashboard')
        except ValidationError as exc:
            if hasattr(exc, 'message_dict'):
                field, errs = next(iter(exc.message_dict.items()))
                prefix = '' if field == '__all__' else f'{field.replace("_", " ").capitalize()}: '
                problem = f'Could not approve check-in — {prefix}{errs[0]}'
            else:
                problem = exc.messages[0]
    else:
        def _label(field):
            if field == '__all__':
                return ''
            label = form.fields[field].label
            return (label or field.replace('_', ' ').capitalize()) + ': '
        detail = ' '.join(f'{_label(field)}{" ".join(errs)}' for field, errs in form.errors.items())
        problem = f'Could not approve check-in — {detail}'
    messages.error(request, problem)
    # Nothing has to be typed again: the page opens with the same values.
    request.session[f'approve-{session.pk}'] = {
        **{name: request.POST.get(name, '')[:500] for name in form.fields if name != 'extra_beds'},
        'extra_beds': request.POST.getlist('extra_beds')[:50],
        'problem': problem,
    }
    return redirect('reception:checkin_detail', pk=session.pk)


@role_required(*RECEPTION_ROLES)
@require_POST
def reject(request, pk):
    session = get_object_or_404(_scoped_sessions(request), pk=pk)
    form = RejectForm(request.POST)
    if form.is_valid():
        reject_checkin(session, request.user, form.cleaned_data['notes'], request)
        messages.success(request, 'Check-in rejected.')
        return redirect('reception:dashboard')
    messages.error(request, 'Add rejection notes.')
    return redirect('reception:checkin_detail', pk=session.pk)


@role_required(*RECEPTION_ROLES)
def guest_register(request):
    guests = _scoped_guests(request).prefetch_related('flags', 'stays', 'stays__bed', 'stays__bed__room', 'documents', 'live_photos')
    query = request.GET.get('q', '')
    status_filter = request.GET.get('status', '')
    nationality_filter = request.GET.get('nationality', '')
    booking_source_filter = request.GET.get('booking_source', '')
    payment_status_filter = request.GET.get('payment_status', '')
    date_from = parse_day(request.GET.get('from'))
    date_to = parse_day(request.GET.get('to'))
    pending_sessions = _scoped_sessions(request)
    today = timezone.localdate()

    if query:
        guests = guests.filter(
            Q(name__icontains=query)
            | ticket_q(query)
            | Q(mobile_number__icontains=query)
            | Q(id_number__icontains=query)
            | Q(nationality__icontains=query)
            | Q(id_type__icontains=query)
            | Q(stays__bed__room__name__icontains=query)
            | Q(stays__bed__label__icontains=query)
            | Q(stays__booking__id__icontains=query)
        ).distinct()
    if nationality_filter:
        guests = guests.filter(nationality__icontains=nationality_filter)
    # One filter() call, so every condition is about the same stay.
    stay_filters = {}
    if date_from:
        stay_filters['stays__check_in_date__gte'] = date_from
    if date_to:
        stay_filters['stays__checkout_date__lte'] = date_to
    if booking_source_filter:
        stay_filters['stays__booking_source'] = booking_source_filter
    if payment_status_filter:
        stay_filters['stays__payment_status'] = payment_status_filter
        stay_filters['stays__status__in'] = GuestStay.COUNTED_STATUSES
    if stay_filters:
        guests = guests.filter(**stay_filters)

    if status_filter == 'checked_in':
        guests = guests.filter(stays__status=GuestStay.Status.APPROVED)
    elif status_filter == 'checked_out':
        guests = guests.filter(stays__status=GuestStay.Status.CHECKED_OUT)
    elif status_filter == 'pending':
        guests = guests.filter(checkin_sessions__status=GuestCheckinSession.Status.PENDING_RECEPTION)
    elif status_filter == 'flagged':
        guests = guests.filter(flags__is_active=True)
    elif status_filter == 'today_checkins':
        guests = guests.filter(stays__check_in_date=today, stays__status=GuestStay.Status.APPROVED)
    elif status_filter == 'today_checkouts':
        guests = guests.filter(stays__checkout_date=today, stays__status=GuestStay.Status.APPROVED)
    elif status_filter == 'vip':
        guests = guests.filter(flags__flag_type=GuestFlag.FlagType.PREVIOUS_INCIDENT, flags__is_active=True)

    stays = _scoped_stays(request).order_by('-created_at')
    active_guest_ids = stays.filter(status=GuestStay.Status.APPROVED).values_list('guest_id', flat=True).distinct()
    checked_out_today = stays.filter(status=GuestStay.Status.CHECKED_OUT, checked_out_at__date=today).count()
    flagged_count = _scoped_guests(request).filter(flags__is_active=True).distinct().count()
    nationalities = _scoped_guests(request).exclude(nationality='').values_list('nationality', flat=True).distinct().order_by('nationality')[:40]

    # Build a map of guest_id → active stay for quick action links
    active_stays_map = {}
    for stay in stays.filter(status=GuestStay.Status.APPROVED):
        if stay.guest_id not in active_stays_map:
            active_stays_map[stay.guest_id] = stay

    # Build a map of guest_id → latest pending session
    pending_session_map = {}
    for session in pending_sessions:
        if session.guest_id and session.guest_id not in pending_session_map:
            pending_session_map[session.guest_id] = session

    guest_page = paginate(request, guests.distinct(), per_page=25)
    guest_ids = [guest.pk for guest in guest_page]

    # Bulk-computed per-guest figures — a handful of queries for the whole
    # page instead of ~7 queries per guest row.
    visit_counts = {
        row['guest_id']: row['total']
        for row in GuestStay.objects.filter(guest_id__in=guest_ids).values('guest_id').annotate(total=Count('id'))
    }
    last_stays_by_guest = {}
    for stay in GuestStay.objects.filter(guest_id__in=guest_ids).order_by('guest_id', '-created_at'):
        last_stays_by_guest.setdefault(stay.guest_id, stay)
    spend_totals = spend_by_guest(guest_ids)

    # Loyalty eligibility badge — bulk-fetch everything it needs (tiers,
    # booking-source rules, and *completed*-stay counts specifically) once
    # for the whole page rather than per guest row. This intentionally
    # doesn't reuse `visit_counts` above: that column counts every stay
    # (any status) for the "Visits" column, but loyalty eligibility must
    # only count completed (checked-out) stays — see
    # loyalty.services.guest_stats for why.
    from loyalty.models import LoyaltyDiscountTier
    from loyalty.services import best_tier_for_stats, is_booking_source_eligible, source_eligibility_map

    active_loyalty_tiers = list(LoyaltyDiscountTier.objects.filter(active=True).order_by('-discount_percent'))
    loyalty_source_map = source_eligibility_map()
    completed_stay_counts = {
        row['guest_id']: row['total']
        for row in GuestStay.objects.filter(
            guest_id__in=guest_ids, status=GuestStay.Status.CHECKED_OUT,
        ).values('guest_id').annotate(total=Count('id'))
    }

    for guest in guest_page:
        guest.visit_count = visit_counts.get(guest.pk, 0)
        guest.last_stay = last_stays_by_guest.get(guest.pk)
        guest.active_stay = active_stays_map.get(guest.pk)
        guest.pending_session = pending_session_map.get(guest.pk)
        guest.total_spend = spend_totals.get(guest.pk, 0)
        # Only meaningful when there's a current stay to redeem it against,
        # and only if this stay's booking source is loyalty-eligible.
        guest.loyalty_tier = None
        if guest.active_stay and is_booking_source_eligible(guest.active_stay.booking_source, loyalty_source_map):
            guest.loyalty_tier = best_tier_for_stats(
                completed_stay_counts.get(guest.pk, 0), guest.total_spend, tiers=active_loyalty_tiers,
            )

        # Determine display status
        if guest.active_stay:
            if guest.active_stay.payment_status in [GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL]:
                guest.display_status = 'payment'
                guest.display_status_label = 'Pending Payment'
            else:
                guest.display_status = 'good'
                guest.display_status_label = 'Checked In'
        elif guest.pending_session:
            guest.display_status = 'warn'
            guest.display_status_label = 'Pending Verification'
        elif guest.last_stay and guest.last_stay.status == GuestStay.Status.CHECKED_OUT:
            guest.display_status = 'danger'
            guest.display_status_label = 'Checked Out'
        elif guest.last_stay and guest.last_stay.status == GuestStay.Status.PENDING:
            guest.display_status = 'info'
            guest.display_status_label = 'Reserved'
        else:
            guest.display_status = 'neutral'
            guest.display_status_label = 'Profile Only'

    today_checkins_count = stays.filter(check_in_date=today, status=GuestStay.Status.APPROVED).count()
    today_checkouts_count = stays.filter(checkout_date=today, status=GuestStay.Status.APPROVED).count()

    context = {
        'guests': guest_page,
        'stays': stays[:40],
        'query': query,
        'status_filter': status_filter,
        'nationality_filter': nationality_filter,
        'booking_source_filter': booking_source_filter,
        'payment_status_filter': payment_status_filter,
        'date_from': date_from,
        'date_to': date_to,
        'nationalities': nationalities,
        'booking_source_choices': GuestCheckinSession.BookingSource.choices,
        'payment_status_choices': GuestStay.PaymentStatus.choices,
        'total_guests': _scoped_guests(request).count(),
        'active_guests_count': len(active_guest_ids),
        'checked_in_count': len(active_guest_ids),
        'today_checkins_count': today_checkins_count,
        'today_checkouts_count': today_checkouts_count,
        'checkouts_today_count': checked_out_today,
        'pending_verification_count': pending_sessions.filter(status=GuestCheckinSession.Status.PENDING_RECEPTION).count(),
        'flagged_guests_count': flagged_count,
    }
    return render(request, 'reception/guest_register.html', context)


@role_required(*RECEPTION_ROLES)
def guest_profile(request, pk):
    guest = get_object_or_404(
        _scoped_guests(request).prefetch_related('flags', 'documents', 'live_photos', 'checkin_sessions'),
        pk=pk,
    )
    stays_queryset = _scoped_stays(request).filter(guest=guest).prefetch_related('payments', 'stay_notes')
    current_stay = stays_queryset.filter(status=GuestStay.Status.APPROVED).first()
    latest_stay = current_stay or stays_queryset.first()
    stays = stays_queryset[:20]
    payments = Payment.objects.select_related('stay', 'property').filter(Q(guest=guest) | Q(stay__guest=guest))[:20]
    documents = GuestDocument.objects.select_related('property', 'guest').filter(guest=guest)[:10]
    live_photos = GuestLivePhoto.objects.select_related('property', 'guest').filter(guest=guest)[:10]
    sessions = guest.checkin_sessions.select_related('property').order_by('-created_at')[:10]

    total_visits = stays_queryset.count()
    nights_expr = ExpressionWrapper(F('checkout_date') - F('check_in_date'), output_field=DurationField())
    total_nights_duration = stays_queryset.aggregate(total=Sum(nights_expr))['total']
    total_nights = total_nights_duration.days if total_nights_duration else 0
    purchase_revenue = GuestPurchase.objects.filter(
        guest=guest,
        payment_status=GuestPurchase.PaymentStatus.COLLECTED,
    ).aggregate(total=Sum('total'))['total'] or 0
    # A shop sale has its own payment, so take it out of the room figure.
    total_revenue = spend_by_guest([guest.pk]).get(guest.pk, 0)
    room_revenue = max(total_revenue - purchase_revenue, 0)
    pending_purchases = GuestPurchase.objects.filter(guest=guest, payment_status=GuestPurchase.PaymentStatus.PENDING)
    pending_purchase_total = pending_purchases.aggregate(total=Sum('total'))['total'] or 0
    outstanding_stays = stays_queryset.filter(
        payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL],
    ).count()

    timeline = []
    for session in sessions[:4]:
        timeline.append({'label': session.get_status_display(), 'detail': session.verification_status, 'time': session.updated_at, 'icon': 'shield-check', 'status': 'info'})
    for doc in documents[:3]:
        timeline.append({'label': 'Document uploaded', 'detail': doc.original_filename, 'time': doc.created_at, 'icon': 'file-text', 'status': 'neutral'})
    for payment in payments[:3]:
        timeline.append({'label': 'Payment collected', 'detail': f'{payment.get_method_display()} / ₹{payment.amount}', 'time': payment.paid_at, 'icon': 'indian-rupee', 'status': 'good'})
    if latest_stay and latest_stay.approved_at:
        timeline.append({'label': 'Check-in completed', 'detail': latest_stay.bed or latest_stay.property, 'time': latest_stay.approved_at, 'icon': 'log-in', 'status': 'good'})
    timeline = sorted(timeline, key=lambda item: item['time'], reverse=True)[:10]

    # International Guest / Form III status — reuses the same
    # requires_c_form flag and validate_c_form_completeness() gate that
    # already drive the guest wizard branch and the approve_checkin
    # hard-block, so this can never disagree with them.
    c_form_stay = current_stay or latest_stay
    c_form_status = 'not_required'
    c_form_missing = []
    c_form_session = None
    if guest.is_foreign_national:
        if not guest.requires_c_form:
            c_form_status = 'not_required'
        elif c_form_stay:
            is_complete, missing = validate_c_form_completeness(c_form_stay)
            c_form_status = 'complete' if is_complete else 'incomplete'
            c_form_missing = missing
            c_form_session = getattr(c_form_stay, 'session', None)
        else:
            c_form_status = 'incomplete'
            c_form_missing = ['No stay on record yet']

    return render(request, 'reception/guest_profile.html', {
        'guest': guest,
        'current_stay': current_stay,
        'latest_stay': latest_stay,
        'stays': stays,
        'payments': payments,
        'documents': documents,
        'live_photos': live_photos,
        'sessions': sessions,
        'timeline': timeline,
        'total_visits': total_visits,
        'total_nights': total_nights,
        'room_revenue': room_revenue,
        'purchase_revenue': purchase_revenue,
        'pending_purchases': pending_purchases[:20],
        'pending_purchase_total': pending_purchase_total,
        'total_revenue': total_revenue,
        'outstanding_stays': outstanding_stays,
        'c_form_stay': c_form_stay,
        'c_form_status': c_form_status,
        'c_form_missing': c_form_missing,
        'c_form_session': c_form_session,
    })


def _scoped_stays(request):
    return scope_queryset(request, GuestStay.objects.select_related('guest', 'property', 'bed', 'bed__room'))


@role_required(*RECEPTION_ROLES)
def active_stays(request):
    # Whoever has to leave first is on top.
    stays = _scoped_stays(request).filter(status=GuestStay.Status.APPROVED).order_by('checkout_date', 'pk')
    query = request.GET.get('q', '').strip()
    if query:
        stays = stays.filter(
            Q(guest__name__icontains=query) | Q(guest__mobile_number__icontains=query) | ticket_q(query, 'guest__')
            | Q(bed__label__icontains=query) | Q(bed__room__name__icontains=query))
    page = paginate(request, stays, per_page=30)
    add_balances(page)
    return render(request, 'reception/active_stays.html', {'stays': page, 'query': query, 'today': timezone.localdate()})


@role_required(*RECEPTION_ROLES)
def stay_detail(request, pk):
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    checkout_form = CheckoutForm()
    room_change_form = RoomChangeForm(property=stay.property, guest=stay.guest, required_bed_count=len(stay.all_beds) or 1)
    note_form = StayNoteForm()

    # Financial data
    purchases_qs = stay_purchases(stay).order_by('-created_at')
    purchase_totals = purchases_qs.aggregate(total=Sum('total'))['total'] or 0
    purchases = purchases_qs[:20]
    room_charge_total = stay.room_charge_total

    # The checkout bill itemizes only what's still owed — purchases already
    # settled at the POS till don't inflate the balance due here.
    in_house = stay.status != GuestStay.Status.CHECKED_OUT
    folio = build_folio(stay, purchase_statuses=[GuestPurchase.PaymentStatus.PENDING] if in_house else None)
    pending_purchase_totals = folio['purchase_total']
    grand_total = folio['grand_total']
    amount_paid = folio['amount_paid']
    balance_due = folio['balance_due']
    folio_lines = folio['purchase_lines']
    discount_line = folio['discount_line']

    # Checkout charges the nights actually stayed, so its bill is worked out
    # as if the guest leaves today, not on the planned date.
    leaving = copy.copy(stay)
    leaving.checkout_date = timezone.localdate()
    checkout_folio = build_folio(leaving, purchase_statuses=[GuestPurchase.PaymentStatus.PENDING])

    # Loyalty discount eligibility for the checkout modal — recomputed
    # server-side on every load, never trusted from an earlier page render.
    from loyalty import services as loyalty_services
    from loyalty.models import CouponRedemption

    loyalty_already_redeemed = CouponRedemption.objects.filter(
        stay=stay, status=CouponRedemption.Status.VERIFIED,
    ).select_related('tier').first()
    loyalty_tier = None
    loyalty_ineligible_reason = None
    if not loyalty_already_redeemed and stay.status == GuestStay.Status.APPROVED:
        _eligible, loyalty_tier, loyalty_ineligible_reason = loyalty_services.is_eligible_for_discount(stay.guest, stay)

    # Documents & photos
    documents = GuestDocument.objects.filter(
        guest=stay.guest, property=stay.property,
    ).order_by('-created_at')[:10]
    live_photos = GuestLivePhoto.objects.filter(
        guest=stay.guest, property=stay.property,
    ).order_by('-captured_at')[:10]

    # Payments
    payments = stay_payments(stay).order_by('-paid_at')[:20]

    # Notes & room changes
    notes = stay.stay_notes.select_related('created_by')[:20]
    room_changes = stay.room_changes.select_related('from_bed', 'to_bed', 'changed_by')[:20]

    # Build timeline
    timeline = []
    session = getattr(stay, 'session', None)
    if session:
        if session.created_at:
            timeline.append({
                'icon': 'smartphone',
                'label': 'Check-in started',
                'detail': f'Mobile: {session.mobile_number}',
                'time': session.created_at,
                'status': 'done',
            })
        if session.otp_verified and session.updated_at:
            timeline.append({
                'icon': 'shield-check',
                'label': 'OTP verified',
                'detail': 'Mobile number confirmed',
                'time': session.updated_at,
                'status': 'done',
            })

    if stay.approved_at:
        bed_label = stay.bed_label or 'Unassigned'
        timeline.append({
            'icon': 'bed-double',
            'label': 'Room assigned & checked in',
            'detail': bed_label,
            'time': stay.approved_at,
            'status': 'done',
        })

    for doc in documents[:3]:
        timeline.append({
            'icon': 'id-card',
            'label': 'Identity document uploaded',
            'detail': doc.original_filename,
            'time': doc.created_at,
            'status': 'done',
        })

    for purchase in purchases[:3]:
        timeline.append({
            'icon': 'shopping-bag',
            'label': 'Purchase added',
            'detail': f'{purchase.bill_number} — ₹{purchase.total}',
            'time': purchase.created_at,
            'status': 'done',
        })

    for payment in payments[:3]:
        timeline.append({
            'icon': 'wallet',
            'label': 'Payment received',
            'detail': f'{payment.get_method_display()} — ₹{payment.amount}',
            'time': payment.paid_at,
            'status': 'done',
        })

    for change in room_changes[:3]:
        from_label = f'{change.from_bed.room.name}/{change.from_bed.label}' if change.from_bed else '—'
        to_label = f'{change.to_bed.room.name}/{change.to_bed.label}'
        timeline.append({
            'icon': 'repeat-2',
            'label': 'Room changed',
            'detail': f'{from_label} → {to_label}',
            'time': change.changed_at,
            'status': 'done',
        })

    for note in notes[:3]:
        timeline.append({
            'icon': 'notebook-pen',
            'label': f'Note: {note.get_note_type_display()}',
            'detail': note.body[:80],
            'time': note.created_at,
            'status': 'done',
        })

    if stay.checked_out_at:
        timeline.append({
            'icon': 'log-out',
            'label': 'Checkout completed',
            'detail': f'By {stay.checkout_by.get_username() if stay.checkout_by else "System"}',
            'time': stay.checked_out_at,
            'status': 'done',
        })
    elif stay.status == GuestStay.Status.APPROVED:
        timeline.append({
            'icon': 'log-out',
            'label': 'Checkout pending',
            'detail': f'Expected: {stay.checkout_date}',
            'time': timezone.make_aware(timezone.datetime.combine(stay.checkout_date, timezone.datetime.min.time())) if stay.checkout_date else timezone.now(),
            'status': 'pending',
        })

    def _timeline_sort_key(item):
        t = item['time']
        if hasattr(t, 'timestamp'):
            return t
        return timezone.make_aware(timezone.datetime.combine(t, timezone.datetime.min.time()))

    timeline.sort(key=_timeline_sort_key, reverse=False)

    return render(request, 'reception/stay_detail.html', {
        'stay': stay,
        'checkout_form': checkout_form,
        'room_change_form': room_change_form,
        'note_form': note_form,
        'purchase_totals': purchase_totals,
        'pending_purchase_totals': pending_purchase_totals,
        'folio_lines': folio_lines,
        'discount_line': discount_line,
        'loyalty_already_redeemed': loyalty_already_redeemed,
        'loyalty_tier': loyalty_tier,
        'loyalty_ineligible_reason': loyalty_ineligible_reason,
        'room_charge_total': room_charge_total,
        'grand_total': grand_total,
        'amount_paid': amount_paid,
        'balance_due': balance_due,
        'whatsapp_messages': whatsapp.stay_messages(stay, balance_due),
        'leaving': leaving,
        'checkout_folio': checkout_folio,
        'checkout_due': max(checkout_folio['balance_due'], 0),
        'documents': documents,
        'live_photos': live_photos,
        'payments': payments,
        'purchases': purchases,
        'notes': notes,
        'room_changes': room_changes,
        'timeline': timeline,
        'today': timezone.localdate(),
        'map_start': _map_dates(stay)[0],
        'map_end': _map_dates(stay)[1],
    })


@role_required(*RECEPTION_ROLES)
@require_POST
def checkout(request, pk):
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    form = CheckoutForm(request.POST)
    if form.is_valid():
        try:
            checkout_stay(stay, request.user, form.cleaned_data, request)
            messages.success(request, 'Guest checked out.')
            return redirect('reception:active_stays')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    return redirect('reception:stay_detail', pk=stay.pk)


@role_required(*RECEPTION_ROLES)
@require_POST
def take_payment(request, pk):
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    form = StayPaymentForm(request.POST)
    if form.is_valid():
        try:
            payment = take_stay_payment(
                stay, form.cleaned_data['amount'], form.cleaned_data['method'], request.user,
                form.cleaned_data['reference'], request,
            )
            messages.success(request, f'₹{payment.amount} received from {stay.guest.name}.')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    else:
        messages.error(request, 'Enter the amount received and how it was paid.')
    return redirect('reception:stay_detail', pk=stay.pk)


@role_required(*RECEPTION_ROLES)
@require_POST
def extend_stay_view(request, pk):
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    form = ExtendStayForm(request.POST)
    if form.is_valid():
        try:
            extend_stay(stay, form.cleaned_data['new_checkout_date'], request.user, request)
            messages.success(request, 'Stay extended.')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    else:
        messages.error(request, 'Enter a valid new checkout date.')
    return redirect('reception:stay_detail', pk=stay.pk)


@role_required(*RECEPTION_ROLES)
@require_POST
def move_stay(request, pk):
    """Dragging a guest on the Stay Calendar: another bed, or more nights."""
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    current = [bed.pk for bed in stay.all_beds]
    try:
        beds, _start, end = read_beds_and_dates(request.POST)
        if end < stay.checkout_date:
            raise ValidationError('To end a stay early, open it and check the guest out.')
        if set(beds) != set(current) and len(current) > 1:
            raise ValidationError('This party has several beds. Open the stay to move them together.')
        with transaction.atomic():
            if end > stay.checkout_date:
                extend_stay(stay, end, request.user, request)
            if set(beds) != set(current):
                change_room(stay, beds[0], request.user, 'Moved on the Stay Calendar', request, extra_to_bed_ids=beds[1:])
    except ValidationError as exc:
        return json_error(exc.messages[0])
    return JsonResponse({'ok': True, 'message': f'{stay.guest.name} updated.'})


@role_required(*RECEPTION_ROLES)
@require_POST
def change_room_view(request, pk):
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    form = RoomChangeForm(request.POST, property=stay.property, guest=stay.guest, required_bed_count=len(stay.all_beds) or 1)
    if form.is_valid():
        try:
            change_room(
                stay,
                form.cleaned_data['to_bed'].pk,
                request.user,
                form.cleaned_data['reason'],
                request,
                extra_to_bed_ids=[bed.pk for bed in form.cleaned_data.get('to_extra_beds', [])],
            )
            messages.success(request, 'Room/bed changed.')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    else:
        def _label(field):
            if field == '__all__':
                return ''
            label = form.fields[field].label
            return (label or field.replace('_', ' ').capitalize()) + ': '
        detail = ' '.join(f'{_label(field)}{" ".join(errs)}' for field, errs in form.errors.items())
        messages.error(request, f'Could not change room — {detail}')
    return redirect('reception:stay_detail', pk=stay.pk)


@role_required(*RECEPTION_ROLES)
@require_POST
def add_stay_note(request, pk):
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    form = StayNoteForm(request.POST)
    if form.is_valid():
        note = form.save(commit=False)
        note.stay = stay
        note.created_by = request.user
        note.save()
        log_action(request, 'stay.note_added', obj=stay, property=stay.property, metadata={'note_type': note.note_type})
        messages.success(request, 'Stay note added.')
    return redirect('reception:stay_detail', pk=stay.pk)


@role_required(*RECEPTION_ROLES)
def police_verification(request):
    stays = _scoped_stays(request).prefetch_related('guest__documents', 'guest__live_photos')
    query = request.GET.get('q', '')
    date_from = parse_day(request.GET.get('from'))
    date_to = parse_day(request.GET.get('to'))
    if query:
        stays = stays.filter(
            Q(guest__name__icontains=query)
            | ticket_q(query, prefix='guest__')
            | Q(guest__mobile_number__icontains=query)
            | Q(guest__id_number__icontains=query)
            | Q(guest__nationality__icontains=query)
            | Q(bed__room__name__icontains=query)
            | Q(bed__label__icontains=query)
        )
    if date_from:
        stays = stays.filter(check_in_date__gte=date_from)
    if date_to:
        stays = stays.filter(check_in_date__lte=date_to)
    return render(request, 'reception/police_verification.html', {
        'stays': paginate(request, stays, per_page=50),
        'query': query,
        'date_from': date_from,
        'date_to': date_to,
        'today': timezone.localdate(),
    })


@role_required(*RECEPTION_ROLES)
def invoice_pdf(request, pk):
    try:
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import A4
    except ImportError:
        messages.error(request, 'PDF generation library not installed.')
        return redirect('reception:stay_detail', pk=pk)

    stay = get_object_or_404(_scoped_stays(request), pk=pk)

    # Full statement — every purchase and payment, not just what's owed.
    folio = build_folio(stay)
    room_charge_total = stay.room_charge_total or 0
    grand_total = folio['grand_total']
    amount_paid = folio['amount_paid']
    balance_due = folio['balance_due']
    payments = folio['payments']

    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    
    # Helper to draw text
    def draw_text(x, y, text, font="Helvetica", size=10):
        p.setFont(font, size)
        p.drawString(x, y, text)

    def draw_right_text(x, y, text, font="Helvetica", size=10):
        p.setFont(font, size)
        p.drawRightString(x, y, text)

    # Header
    y = height - 50
    draw_text(50, y, "Dormer Community", "Helvetica-Bold", 20)
    y -= 15
    draw_text(50, y, f"{stay.property.name}", "Helvetica", 12)
    y -= 15
    draw_text(50, y, f"{stay.property.address}", "Helvetica", 10)
    
    y = height - 50
    draw_right_text(width - 50, y, f"INVOICE", "Helvetica-Bold", 20)
    y -= 15
    draw_right_text(width - 50, y, f"Invoice #: INV-{stay.pk:05d}", "Helvetica", 10)
    y -= 15
    draw_right_text(width - 50, y, f"Date: {timezone.localdate().strftime('%d %b %Y')}", "Helvetica", 10)

    p.line(50, y - 20, width - 50, y - 20)
    y -= 45

    # Guest Details
    col1_x = 50
    col2_x = width / 2
    
    draw_text(col1_x, y, "Billed To:", "Helvetica-Bold", 12)
    draw_text(col2_x, y, "Stay Details:", "Helvetica-Bold", 12)
    y -= 20
    
    draw_text(col1_x, y, f"Guest Name: {stay.guest.name}")
    bed_label = stay.bed_label or "Unassigned"
    draw_text(col2_x, y, f"Room/Bed: {bed_label}")
    y -= 15
    
    draw_text(col1_x, y, f"Mobile: {stay.guest.mobile_number}")
    draw_text(col2_x, y, f"Check-in: {stay.check_in_date.strftime('%d %b %Y')}")
    y -= 15
    
    draw_text(col1_x, y, f"ID: {stay.guest.id_type} {stay.guest.id_number}")
    draw_text(col2_x, y, f"Check-out: {stay.checkout_date.strftime('%d %b %Y')}")
    y -= 15
    
    draw_text(col1_x, y, f"Nationality: {stay.guest.nationality}")
    draw_text(col2_x, y, f"Nights: {stay.stay_nights}")
    y -= 15
    
    draw_text(col2_x, y, f"Source: {stay.booking_source_label}")

    y -= 30
    p.line(50, y, width - 50, y)
    y -= 30

    # Line Items Header
    draw_text(50, y, "Description", "Helvetica-Bold", 12)
    draw_right_text(width - 50, y, "Amount (INR)", "Helvetica-Bold", 12)
    y -= 10
    p.line(50, y, width - 50, y)
    y -= 20

    # Line Items
    draw_text(50, y, "Room Charges")
    draw_right_text(width - 50, y, f"{room_charge_total:,.2f}")
    y -= 20

    for line in folio['purchase_lines']:
        if y < 100:
            p.showPage()
            y = height - 50
        draw_text(50, y, line['label'])
        draw_right_text(width - 50, y, f"{line['amount']:,.2f}")
        y -= 20

    p.line(50, y, width - 50, y)
    y -= 20

    # Totals — kept to short labels here (the narrower 150pt totals column,
    # vs. the full-width line-items above) since "Loyalty discount (15% —
    # Gold):" is too long to sit next to a right-aligned amount without
    # overlapping it; the tier/percent detail is already itemized on the
    # checkout screen and stay detail page.
    draw_text(width - 200, y, "Subtotal:")
    draw_right_text(width - 50, y, f"{folio['subtotal']:,.2f}")
    y -= 20

    if folio['discount_line']:
        draw_text(width - 200, y, "Loyalty Discount:")
        draw_right_text(width - 50, y, f"-{folio['discount_line']['amount']:,.2f}")
        y -= 20

    draw_text(width - 200, y, "Grand Total:", "Helvetica-Bold", 12)
    draw_right_text(width - 50, y, f"{grand_total:,.2f}", "Helvetica-Bold", 12)
    y -= 20
    
    draw_text(width - 200, y, "Amount Paid:")
    draw_right_text(width - 50, y, f"{amount_paid:,.2f}")
    y -= 20
    
    draw_text(width - 200, y, "Balance Due:", "Helvetica-Bold", 12)
    draw_right_text(width - 50, y, f"{balance_due:,.2f}", "Helvetica-Bold", 12)
    y -= 40

    # Payment Records
    if payments:
        draw_text(50, y, "Payment History", "Helvetica-Bold", 12)
        y -= 20
        for payment in payments:
            if y < 100:
                p.showPage()
                y = height - 50
            date_str = timezone.localtime(payment.paid_at).strftime('%d %b %Y %H:%M')
            draw_text(50, y, f"{date_str} - {payment.get_method_display()} - {payment.get_status_display()}")
            draw_right_text(width - 50, y, f"{payment.amount:,.2f}")
            if payment.reference:
                y -= 12
                draw_text(50, y, f"Ref: {payment.reference}", "Helvetica", 8)
            y -= 20
    
    # Footer
    p.line(50, 50, width - 50, 50)
    draw_text(width / 2, 35, "Thank you for staying with Dormer Community.", "Helvetica", 9)
    p.drawCentredString(width / 2, 20, "This invoice is system generated.")
    
    p.showPage()
    p.save()
    buffer.seek(0)
    return FileResponse(buffer, as_attachment=False, filename=f"Invoice_{stay.pk}.pdf")
