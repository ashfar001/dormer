from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from datetime import timedelta

from django.utils import timezone

from audit.utils import log_action
from bookings.models import Booking
from properties.models import Property

from .forms import GuestDetailsForm, GuestDocumentForm, MobileForm, OTPForm
from .image_utils import compress_image_field
from .models import Guest, GuestCheckinSession, GuestDocument, GuestStay
from .services import expire_pending_sessions, generate_otp


def _session_from_request(request):
    session_pk = request.session.get('guest_checkin_session_pk')
    if not session_pk:
        return None
    return GuestCheckinSession.objects.filter(pk=session_pk).select_related('property', 'guest').first()


def qr_start(request, property_code):
    expire_pending_sessions()
    property_obj = get_object_or_404(Property, code=property_code)
    form = MobileForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        mobile_number = form.cleaned_data['mobile_number']
        session = GuestCheckinSession.objects.pending().filter(
            property=property_obj,
            mobile_number=mobile_number,
            expires_at__gt=timezone.now(),
        ).first()
        if session is None:
            session = GuestCheckinSession.objects.create(
                mobile_number=mobile_number,
                otp_code=generate_otp(),
                property=property_obj,
                expires_at=GuestCheckinSession.new_expiry(),
            )
        else:
            session.otp_code = generate_otp()
            session.expires_at = GuestCheckinSession.new_expiry()
            session.save(update_fields=['otp_code', 'expires_at', 'updated_at'])
        request.session['guest_checkin_session_pk'] = session.pk
        messages.info(request, f'Development OTP: {session.otp_code}')
        log_action(request, 'guest.otp_sent', obj=session, property=property_obj)
        return redirect('guests:otp')
    return render(request, 'guests/qr_start.html', {'form': form, 'property': property_obj})


def guest_otp(request):
    session = _session_from_request(request)
    if not session:
        messages.error(request, 'Please start from the property QR link.')
        return redirect('core:home')
    form = OTPForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        if session.verify_otp(form.cleaned_data['otp_code']):
            log_action(request, 'guest.otp_verified', obj=session, property=session.property)
            return redirect('guests:details')
        messages.error(request, 'Invalid or expired OTP.')
    return render(request, 'guests/otp.html', {'form': form, 'session': session})


def guest_details(request):
    session = _session_from_request(request)
    if not session or not session.otp_verified:
        messages.error(request, 'Please verify OTP first.')
        return redirect('guests:otp')

    existing_guest = Guest.objects.filter(mobile_number=session.mobile_number).order_by('-updated_at').first()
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
            'address': existing_guest.address,
            'nationality': existing_guest.nationality,
            'gender': existing_guest.gender,
            'id_type': existing_guest.id_type,
            'id_number': existing_guest.id_number,
        })
    form = GuestDetailsForm(request.POST or None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        guest = Guest.objects.filter(
            mobile_number=form.cleaned_data['mobile_number'],
            id_number=form.cleaned_data['id_number'],
        ).order_by('-updated_at').first()
        guest_data = {
            'name': form.cleaned_data['name'],
            'mobile_number': form.cleaned_data['mobile_number'],
            'address': form.cleaned_data['address'],
            'nationality': form.cleaned_data['nationality'],
            'gender': form.cleaned_data['gender'],
            'id_type': form.cleaned_data['id_type'],
            'id_number': form.cleaned_data['id_number'],
        }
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
            property=session.property,
            guest=guest,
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
        return redirect('guests:id_upload')
    return render(request, 'guests/details.html', {
        'form': form,
        'session': session,
        'existing_guest': existing_guest,
        'id_refresh_required': id_refresh_required,
    })


def guest_id_upload(request):
    session = _session_from_request(request)
    if not session or not session.guest:
        messages.error(request, 'Please submit guest details first.')
        return redirect('guests:details')
    form = GuestDocumentForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        uploaded = form.cleaned_data['file']
        document = form.save(commit=False)
        document.guest = session.guest
        document.session = session
        document.property = session.property
        document.original_filename = uploaded.name
        document.content_type = getattr(uploaded, 'content_type', '')
        document.file_size = uploaded.size
        document.save()
        compress_image_field(document)
        session.status = GuestCheckinSession.Status.PENDING_RECEPTION
        session.progress = 'id_uploaded'
        session.verification_status = 'Pending receptionist verification'
        session.save(update_fields=['status', 'progress', 'verification_status', 'updated_at'])
        log_action(request, 'guest.id_uploaded', obj=document, property=session.property)
        return redirect('guests:status')
    return render(request, 'guests/id_upload.html', {'form': form, 'session': session})


def guest_status(request):
    session = _session_from_request(request)
    return render(request, 'guests/status.html', {'session': session})
