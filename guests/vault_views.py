from datetime import date
from functools import wraps

from django.contrib import messages
from django.contrib.auth import authenticate
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.conf import settings
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import guest_files_admin_required, is_guest_files_admin
from audit.utils import log_action

from .forms import GuestFilesReauthForm
from .models import Guest, GuestDocument, GuestLivePhoto

SESSION_KEY = 'guest_files_verified_until'


def _reauth_minutes():
    return getattr(settings, 'GUEST_FILES_REAUTH_MINUTES', 15)


def _max_attempts():
    return getattr(settings, 'GUEST_FILES_REAUTH_MAX_ATTEMPTS', 5)


def _lockout_minutes():
    return getattr(settings, 'GUEST_FILES_REAUTH_LOCKOUT_MINUTES', 15)


def _attempt_cache_key(user):
    return f'guest_files_reauth_attempts:{user.pk}'


def _is_locked_out(user):
    return cache.get(_attempt_cache_key(user), 0) >= _max_attempts()


def _record_failed_attempt(user):
    key = _attempt_cache_key(user)
    attempts = cache.get(key, 0) + 1
    cache.set(key, attempts, timeout=_lockout_minutes() * 60)
    return attempts


def _clear_attempts(user):
    cache.delete(_attempt_cache_key(user))


def is_vault_unlocked(request):
    verified_until = request.session.get(SESSION_KEY)
    if not verified_until:
        return False
    try:
        return timezone.now().timestamp() < float(verified_until)
    except (TypeError, ValueError):
        return False


def _lock_vault(request):
    request.session.pop(SESSION_KEY, None)


def vault_unlocked_required(view_func):
    @wraps(view_func)
    @guest_files_admin_required
    def wrapped(request, *args, **kwargs):
        if not is_vault_unlocked(request):
            next_url = request.get_full_path()
            return redirect(f"{reverse('vault:vault_reauth')}?next={next_url}")
        return view_func(request, *args, **kwargs)
    return wrapped


@guest_files_admin_required
def vault_reauth(request):
    next_url = request.GET.get('next') or request.POST.get('next') or reverse('vault:vault_library')
    if is_vault_unlocked(request):
        return redirect(next_url)

    locked_out = _is_locked_out(request.user)
    form = GuestFilesReauthForm(request.POST or None)

    if request.method == 'POST':
        if locked_out:
            messages.error(request, 'Too many failed attempts. Try again later.')
        elif form.is_valid():
            password = form.cleaned_data['password']
            verified_user = authenticate(request, username=request.user.get_username(), password=password)
            if verified_user is not None and verified_user.pk == request.user.pk:
                _clear_attempts(request.user)
                expiry = timezone.now() + timezone.timedelta(minutes=_reauth_minutes())
                request.session[SESSION_KEY] = expiry.timestamp()
                log_action(request, 'guest_files.reauth_success', obj=request.user)
                return redirect(next_url)
            attempts = _record_failed_attempt(request.user)
            log_action(request, 'guest_files.reauth_failed', obj=request.user, metadata={'attempt': attempts})
            locked_out = _is_locked_out(request.user)
            if locked_out:
                messages.error(request, 'Too many failed attempts. Guest Files access is temporarily locked.')
            else:
                messages.error(request, 'Incorrect password.')

    return render(request, 'guests/vault_reauth.html', {
        'form': form,
        'next': next_url,
        'locked_out': locked_out,
        'lockout_minutes': _lockout_minutes(),
    })


def _parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _scoped_queryset(request, queryset, property_field='property'):
    profile = getattr(request.user, 'staff_profile', None)
    staff_property = getattr(profile, 'property', None)
    if staff_property and not request.user.is_superuser:
        return queryset.filter(**{property_field: staff_property})
    return queryset


@vault_unlocked_required
def vault_library(request):
    documents = GuestDocument.objects.select_related('guest', 'property')
    photos = GuestLivePhoto.objects.select_related('guest', 'property')
    documents = _scoped_queryset(request, documents)
    photos = _scoped_queryset(request, photos)

    query = request.GET.get('q', '').strip()
    doc_type = request.GET.get('doc_type', '')
    month = request.GET.get('month', '')
    exact_date = request.GET.get('date', '')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    nationality_filter = request.GET.get('nationality', '')
    sort = request.GET.get('sort', 'recent')

    guests = Guest.objects.filter(
        pk__in=set(documents.values_list('guest_id', flat=True)) | set(photos.values_list('guest_id', flat=True))
    )

    if query:
        filename_guest_ids = set(documents.filter(original_filename__icontains=query).values_list('guest_id', flat=True))
        filename_guest_ids |= set(photos.filter(original_filename__icontains=query).values_list('guest_id', flat=True))
        name_matches = guests.filter(name__icontains=query) | guests.filter(mobile_number__icontains=query) | guests.filter(nationality__icontains=query)
        guests = guests.filter(pk__in=set(name_matches.values_list('pk', flat=True)) | filename_guest_ids)

    parsed_exact_date = _parse_date(exact_date)
    parsed_date_from = _parse_date(date_from)
    parsed_date_to = _parse_date(date_to)

    if parsed_exact_date:
        documents = documents.filter(created_at__date=parsed_exact_date)
        photos = photos.filter(captured_at__date=parsed_exact_date)
    elif parsed_date_from or parsed_date_to:
        if parsed_date_from:
            documents = documents.filter(created_at__date__gte=parsed_date_from)
            photos = photos.filter(captured_at__date__gte=parsed_date_from)
        if parsed_date_to:
            documents = documents.filter(created_at__date__lte=parsed_date_to)
            photos = photos.filter(captured_at__date__lte=parsed_date_to)
    elif month:
        try:
            year_str, month_str = month.split('-')
            year, month_num = int(year_str), int(month_str)
        except (ValueError, IndexError):
            year = month_num = None
        if year and month_num:
            documents = documents.filter(created_at__year=year, created_at__month=month_num)
            photos = photos.filter(captured_at__year=year, captured_at__month=month_num)

    if doc_type == 'photo':
        documents = documents.none()
    elif doc_type:
        documents = documents.filter(document_type=doc_type)
        photos = photos.none()

    guest_ids_with_docs = set(documents.values_list('guest_id', flat=True))
    guest_ids_with_photos = set(photos.values_list('guest_id', flat=True))
    guests = guests.filter(pk__in=guest_ids_with_docs | guest_ids_with_photos)

    guest_list = list(guests)
    if nationality_filter == 'foreign':
        guest_list = [g for g in guest_list if g.is_foreign]
    elif nationality_filter == 'domestic':
        guest_list = [g for g in guest_list if not g.is_foreign]

    if sort == 'name':
        guest_list.sort(key=lambda g: g.name.lower())
    elif sort == 'oldest':
        guest_list.sort(key=lambda g: g.pk)
    else:
        guest_list.sort(key=lambda g: g.last_id_uploaded_at or g.created_at, reverse=True)

    doc_by_guest = {}
    for doc in documents.order_by('-created_at'):
        doc_by_guest.setdefault(doc.guest_id, []).append(doc)
    photo_by_guest = {}
    for photo in photos.order_by('-captured_at'):
        photo_by_guest.setdefault(photo.guest_id, []).append(photo)

    guest_cards = []
    for guest in guest_list:
        guest_docs = doc_by_guest.get(guest.pk, [])
        guest_cards.append({
            'guest': guest,
            'photos': photo_by_guest.get(guest.pk, []),
            'id_proofs': [d for d in guest_docs if d.document_type == GuestDocument.DocumentType.ID_PROOF],
            'passports': [d for d in guest_docs if d.document_type == GuestDocument.DocumentType.PASSPORT],
            'visas': [d for d in guest_docs if d.document_type == GuestDocument.DocumentType.VISA],
            'others': [d for d in guest_docs if d.document_type == GuestDocument.DocumentType.OTHER],
        })

    log_action(request, 'guest_files.library_accessed', metadata={'query': query, 'doc_type': doc_type})

    return render(request, 'guests/vault_library.html', {
        'guest_cards': guest_cards,
        'query': query,
        'doc_type': doc_type,
        'month': month,
        'date': exact_date,
        'date_from': date_from,
        'date_to': date_to,
        'nationality_filter': nationality_filter,
        'sort': sort,
        'document_types': [('photo', 'Guest Photograph')] + list(GuestDocument.DocumentType.choices),
        'total_guests': len(guest_cards),
        'total_documents': documents.count(),
        'total_photos': photos.count(),
        'verified_until_minutes': _reauth_minutes(),
    })


@vault_unlocked_required
def vault_document(request, pk):
    document_obj = get_object_or_404(GuestDocument.objects.select_related('property', 'guest'), pk=pk)
    scoped = _scoped_queryset(request, GuestDocument.objects.filter(pk=pk))
    if not scoped.exists():
        raise Http404
    download = request.GET.get('download') == '1'
    action = 'guest_files.document_downloaded' if download else 'guest_files.document_viewed'
    log_action(request, action, obj=document_obj, property=document_obj.property, metadata={'document_type': document_obj.document_type})
    return FileResponse(document_obj.file.open('rb'), as_attachment=download, filename=document_obj.original_filename)


@vault_unlocked_required
def vault_live_photo(request, pk):
    photo = get_object_or_404(GuestLivePhoto.objects.select_related('property', 'guest'), pk=pk)
    scoped = _scoped_queryset(request, GuestLivePhoto.objects.filter(pk=pk))
    if not scoped.exists():
        raise Http404
    download = request.GET.get('download') == '1'
    action = 'guest_files.photo_downloaded' if download else 'guest_files.photo_viewed'
    log_action(request, action, obj=photo, property=photo.property)
    return FileResponse(photo.file.open('rb'), as_attachment=download, filename=photo.original_filename or 'live-photo.jpg')
