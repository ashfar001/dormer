import base64
import uuid
from io import BytesIO

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db.models import Count, Sum
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.utils import log_action
from finance.models import Payment
from inventory.models import GuestPurchase
from properties.models import Bed, Property

from .forms import ApprovalForm, CheckoutForm, RejectForm, RoomChangeForm, StayNoteForm
from .image_utils import compress_image_field
from .models import Guest, GuestCheckinSession, GuestDocument, GuestFlag, GuestLivePhoto, GuestStay
from .services import approve_checkin, change_room, checkout_stay, expire_pending_sessions, reject_checkin


def _staff_property(user):
    profile = getattr(user, 'staff_profile', None)
    return getattr(profile, 'property', None)


def _desk_property(user):
    return _staff_property(user) or Property.objects.order_by('name').first()


def _qr_data_uri(payload):
    try:
        import qrcode
    except ImportError:
        return ''

    buffer = BytesIO()
    image = qrcode.make(payload)
    image.save(buffer, format='PNG')
    return f'data:image/png;base64,{base64.b64encode(buffer.getvalue()).decode("ascii")}'


def _scoped_sessions(user):
    queryset = GuestCheckinSession.objects.select_related('guest', 'property').pending()
    property_obj = _staff_property(user)
    if property_obj and not user.is_superuser:
        queryset = queryset.filter(property=property_obj)
    return queryset


@login_required
def desk_qr(request):
    property_obj = _desk_property(request.user)
    guest_url = request.build_absolute_uri(f'/qr/{property_obj.code}/') if property_obj else ''
    context = {
        'property': property_obj,
        'guest_url': guest_url,
        'qr_data_uri': _qr_data_uri(guest_url) if guest_url else '',
    }
    return render(request, 'reception/desk_qr.html', context)


@login_required
def dashboard(request):
    expire_pending_sessions()
    sessions = _scoped_sessions(request.user).filter(status=GuestCheckinSession.Status.PENDING_RECEPTION)
    property_obj = _staff_property(request.user)
    beds = Bed.objects.select_related('room')
    if property_obj and not request.user.is_superuser:
        beds = beds.filter(room__property=property_obj)
    return render(request, 'reception/dashboard.html', {'sessions': sessions, 'beds': beds[:80]})


@login_required
def queue_status(request):
    expire_pending_sessions()
    sessions = _scoped_sessions(request.user).filter(status=GuestCheckinSession.Status.PENDING_RECEPTION)
    property_obj = _staff_property(request.user)
    beds = Bed.objects.select_related('room')
    if property_obj and not request.user.is_superuser:
        beds = beds.filter(room__property=property_obj)
    bed_counts = {row['status']: row['total'] for row in beds.values('status').annotate(total=Count('id'))}
    return JsonResponse({
        'pending_count': sessions.count(),
        'available_beds_count': bed_counts.get(Bed.Status.AVAILABLE, 0),
        'occupied_beds_count': bed_counts.get(Bed.Status.OCCUPIED, 0),
        'cleaning_beds_count': bed_counts.get(Bed.Status.CLEANING, 0),
        'latest_sessions': [
            {
                'guest': session.guest.name if session.guest else 'Guest pending',
                'mobile': session.mobile_number,
                'submitted': session.created_at.strftime('%H:%M'),
                'status': session.verification_status,
            }
            for session in sessions[:5]
        ],
    })


@login_required
def checkin_detail(request, pk):
    session = get_object_or_404(_scoped_sessions(request.user), pk=pk)
    duplicate_guests = Guest.objects.filter(
        Q(mobile_number=session.mobile_number) | Q(id_number=getattr(session.guest, 'id_number', None))
    ).exclude(pk=getattr(session.guest, 'pk', None))
    active_flags = session.guest.flags.filter(is_active=True) if session.guest else []
    risk_score = min(100, duplicate_guests.count() * 30 + active_flags.count() * 45 + (0 if session.live_photos.exists() else 15))
    risk_label = 'High' if risk_score >= 60 else 'Review' if risk_score >= 20 else 'Low'
    approval_form = ApprovalForm(property=session.property, guest=session.guest)
    reject_form = RejectForm()
    return render(request, 'reception/checkin_detail.html', {
        'session': session,
        'stay': getattr(session, 'stay', None),
        'documents': session.documents.all(),
        'live_photos': session.live_photos.all(),
        'duplicate_guests': duplicate_guests,
        'active_flags': active_flags,
        'risk_score': risk_score,
        'risk_label': risk_label,
        'approval_form': approval_form,
        'reject_form': reject_form,
    })


@login_required
@require_POST
def capture_live_photo(request, pk):
    session = get_object_or_404(_scoped_sessions(request.user), pk=pk)
    image_data = request.POST.get('image_data', '')
    if not image_data.startswith('data:image/'):
        return JsonResponse({'ok': False, 'error': 'Invalid image data.'}, status=400)
    try:
        header, encoded = image_data.split(',', 1)
        binary = base64.b64decode(encoded)
    except ValueError:
        return JsonResponse({'ok': False, 'error': 'Invalid image payload.'}, status=400)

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


@login_required
@require_POST
def approve(request, pk):
    session = get_object_or_404(_scoped_sessions(request.user), pk=pk)
    form = ApprovalForm(request.POST, property=session.property, guest=session.guest)
    if not session.documents.exists():
        messages.error(request, 'Upload ID proof before approval.')
        return redirect('reception:checkin_detail', pk=session.pk)
    if not session.live_photos.exists():
        messages.error(request, 'Capture a receptionist live photo before approval.')
        return redirect('reception:checkin_detail', pk=session.pk)
    if form.is_valid():
        try:
            approve_checkin(
                session,
                form.cleaned_data['bed'].pk,
                request.user,
                form.cleaned_data['notes'],
                request,
                form.cleaned_data['payment_status'],
            )
            messages.success(request, 'Check-in approved and bed assigned.')
            return redirect('reception:dashboard')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    else:
        messages.error(request, 'Please select a valid available bed.')
    return redirect('reception:checkin_detail', pk=session.pk)


@login_required
@require_POST
def reject(request, pk):
    session = get_object_or_404(_scoped_sessions(request.user), pk=pk)
    form = RejectForm(request.POST)
    if form.is_valid():
        reject_checkin(session, request.user, form.cleaned_data['notes'], request)
        messages.success(request, 'Check-in rejected.')
        return redirect('reception:dashboard')
    messages.error(request, 'Add rejection notes.')
    return redirect('reception:checkin_detail', pk=session.pk)


@login_required
def guest_register(request):
    guests = Guest.objects.all().prefetch_related('flags', 'stays', 'documents', 'live_photos')
    query = request.GET.get('q', '')
    status_filter = request.GET.get('status', '')
    nationality_filter = request.GET.get('nationality', '')
    date_from = request.GET.get('from', '')
    date_to = request.GET.get('to', '')
    pending_sessions = _scoped_sessions(request.user)
    if query:
        guests = guests.filter(
            Q(name__icontains=query)
            | Q(mobile_number__icontains=query)
            | Q(id_number__icontains=query)
            | Q(nationality__icontains=query)
            | Q(id_type__icontains=query)
            | Q(stays__bed__room__name__icontains=query)
            | Q(stays__booking__id__icontains=query)
        ).distinct()
    if nationality_filter:
        guests = guests.filter(nationality__icontains=nationality_filter)
    if date_from:
        guests = guests.filter(stays__check_in_date__gte=date_from)
    if date_to:
        guests = guests.filter(stays__checkout_date__lte=date_to)
    if status_filter == 'checked_in':
        guests = guests.filter(stays__status=GuestStay.Status.APPROVED)
    elif status_filter == 'checked_out':
        guests = guests.filter(stays__status=GuestStay.Status.CHECKED_OUT)
    elif status_filter == 'pending':
        guests = guests.filter(checkin_sessions__status=GuestCheckinSession.Status.PENDING_RECEPTION)
    elif status_filter == 'flagged':
        guests = guests.filter(flags__is_active=True)
    elif status_filter == 'vip':
        guests = guests.filter(flags__flag_type=GuestFlag.FlagType.PREVIOUS_INCIDENT, flags__is_active=True)

    stays = _scoped_stays(request.user).order_by('-created_at')
    active_guest_ids = stays.filter(status=GuestStay.Status.APPROVED).values_list('guest_id', flat=True).distinct()
    checked_out_today = stays.filter(status=GuestStay.Status.CHECKED_OUT, checked_out_at__date=timezone.localdate()).count()
    flagged_count = Guest.objects.filter(flags__is_active=True).distinct().count()
    nationalities = Guest.objects.exclude(nationality='').values_list('nationality', flat=True).distinct().order_by('nationality')[:40]
    guest_list = list(guests.distinct()[:100])
    for guest in guest_list:
        guest.visit_count = guest.stays.count()
        guest.last_stay = guest.stays.first()
        room_total = Payment.objects.filter(
            Q(guest=guest) | Q(stay__guest=guest),
            status=Payment.Status.COLLECTED,
        ).aggregate(total=Sum('amount'))['total'] or 0
        purchase_total = GuestPurchase.objects.filter(
            guest=guest,
            payment_status=GuestPurchase.PaymentStatus.COLLECTED,
        ).aggregate(total=Sum('total'))['total'] or 0
        guest.total_spend = room_total + purchase_total

    context = {
        'guests': guest_list,
        'stays': stays[:40],
        'query': query,
        'status_filter': status_filter,
        'nationality_filter': nationality_filter,
        'date_from': date_from,
        'date_to': date_to,
        'nationalities': nationalities,
        'total_guests': Guest.objects.count(),
        'active_guests_count': len(active_guest_ids),
        'checked_in_count': len(active_guest_ids),
        'checkouts_today_count': checked_out_today,
        'pending_verification_count': pending_sessions.filter(status=GuestCheckinSession.Status.PENDING_RECEPTION).count(),
        'flagged_guests_count': flagged_count,
    }
    return render(request, 'reception/guest_register.html', context)


@login_required
def guest_profile(request, pk):
    guest = get_object_or_404(
        Guest.objects.prefetch_related('flags', 'documents', 'live_photos', 'checkin_sessions'),
        pk=pk,
    )
    stays_queryset = _scoped_stays(request.user).filter(guest=guest).prefetch_related('payments', 'stay_notes')
    current_stay = stays_queryset.filter(status=GuestStay.Status.APPROVED).first()
    latest_stay = current_stay or stays_queryset.first()
    stays = stays_queryset[:20]
    payments = Payment.objects.select_related('stay', 'property').filter(Q(guest=guest) | Q(stay__guest=guest))[:20]
    documents = GuestDocument.objects.select_related('property', 'guest').filter(guest=guest)[:10]
    live_photos = GuestLivePhoto.objects.select_related('property', 'guest').filter(guest=guest)[:10]
    sessions = guest.checkin_sessions.select_related('property').order_by('-created_at')[:10]

    total_visits = stays_queryset.count()
    total_nights = sum(
        max((s.checkout_date - s.check_in_date).days, 0)
        for s in stays_queryset[:100]
    )
    room_revenue = Payment.objects.filter(
        Q(guest=guest) | Q(stay__guest=guest),
        status=Payment.Status.COLLECTED,
    ).aggregate(total=Sum('amount'))['total'] or 0
    purchase_revenue = GuestPurchase.objects.filter(
        guest=guest,
        payment_status=GuestPurchase.PaymentStatus.COLLECTED,
    ).aggregate(total=Sum('total'))['total'] or 0
    total_revenue = room_revenue + purchase_revenue
    outstanding_stays = stays_queryset.filter(
        payment_status__in=[GuestStay.PaymentStatus.UNPAID, GuestStay.PaymentStatus.PARTIAL],
    ).count()

    timeline = []
    for session in sessions[:4]:
        timeline.append({'label': session.get_status_display(), 'detail': session.verification_status, 'time': session.updated_at})
    for doc in documents[:3]:
        timeline.append({'label': 'Document uploaded', 'detail': doc.original_filename, 'time': doc.created_at})
    for payment in payments[:3]:
        timeline.append({'label': 'Payment collected', 'detail': f'{payment.get_method_display()} / ₹{payment.amount}', 'time': payment.paid_at})
    if latest_stay and latest_stay.approved_at:
        timeline.append({'label': 'Check-in completed', 'detail': latest_stay.bed or latest_stay.property, 'time': latest_stay.approved_at})
    timeline = sorted(timeline, key=lambda item: item['time'], reverse=True)[:10]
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
        'total_revenue': total_revenue,
        'outstanding_stays': outstanding_stays,
    })


def _scoped_stays(user):
    queryset = GuestStay.objects.select_related('guest', 'property', 'bed', 'bed__room')
    property_obj = _staff_property(user)
    if property_obj and not user.is_superuser:
        queryset = queryset.filter(property=property_obj)
    return queryset


@login_required
def active_stays(request):
    stays = _scoped_stays(request.user).filter(status=GuestStay.Status.APPROVED)
    return render(request, 'reception/active_stays.html', {'stays': stays})


@login_required
def stay_detail(request, pk):
    stay = get_object_or_404(_scoped_stays(request.user), pk=pk)
    checkout_form = CheckoutForm()
    room_change_form = RoomChangeForm(property=stay.property, guest=stay.guest)
    note_form = StayNoteForm()
    return render(request, 'reception/stay_detail.html', {
        'stay': stay,
        'checkout_form': checkout_form,
        'room_change_form': room_change_form,
        'note_form': note_form,
        'notes': stay.stay_notes.select_related('created_by')[:20],
        'room_changes': stay.room_changes.select_related('from_bed', 'to_bed', 'changed_by')[:20],
    })


@login_required
@require_POST
def checkout(request, pk):
    stay = get_object_or_404(_scoped_stays(request.user), pk=pk)
    form = CheckoutForm(request.POST)
    if form.is_valid():
        try:
            checkout_stay(stay, request.user, form.cleaned_data['bed_status'], form.cleaned_data['notes'], request)
            messages.success(request, 'Guest checked out.')
            return redirect('reception:active_stays')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    return redirect('reception:stay_detail', pk=stay.pk)


@login_required
@require_POST
def change_room_view(request, pk):
    stay = get_object_or_404(_scoped_stays(request.user), pk=pk)
    form = RoomChangeForm(request.POST, property=stay.property, guest=stay.guest)
    if form.is_valid():
        try:
            change_room(stay, form.cleaned_data['to_bed'].pk, request.user, form.cleaned_data['reason'], request)
            messages.success(request, 'Room/bed changed.')
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
    return redirect('reception:stay_detail', pk=stay.pk)


@login_required
@require_POST
def add_stay_note(request, pk):
    stay = get_object_or_404(_scoped_stays(request.user), pk=pk)
    form = StayNoteForm(request.POST)
    if form.is_valid():
        note = form.save(commit=False)
        note.stay = stay
        note.created_by = request.user
        note.save()
        log_action(request, 'stay.note_added', obj=stay, property=stay.property, metadata={'note_type': note.note_type})
        messages.success(request, 'Stay note added.')
    return redirect('reception:stay_detail', pk=stay.pk)


@login_required
def police_verification(request):
    stays = _scoped_stays(request.user).prefetch_related('guest__documents', 'guest__live_photos')
    query = request.GET.get('q', '')
    if query:
        stays = stays.filter(
            Q(guest__name__icontains=query)
            | Q(guest__mobile_number__icontains=query)
            | Q(guest__id_number__icontains=query)
            | Q(guest__nationality__icontains=query)
            | Q(check_in_date__icontains=query)
            | Q(bed__room__name__icontains=query)
            | Q(bed__label__icontains=query)
        )
    return render(request, 'reception/police_verification.html', {'stays': stays[:150], 'query': query, 'today': timezone.localdate()})
