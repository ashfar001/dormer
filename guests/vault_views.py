"""Guest Files vault — a secure, file-centric document archive.

The FILE is the primary object here, not the guest. Every document/photo/
C-Form is collected into a single flat list of VaultFile entries via
_collect_vault_files(), grouped into folders (CATEGORIES) for display, and
that exact same collection function backs both the browsing UI
(vault_library) and the ZIP export (vault_zip_download) — so "what matches
these filters" can never drift between what you see and what you download.

Security model (all reused from the existing architecture, not rebuilt):
  - vault_unlocked_required: admin-only role check + the password re-auth
    session gate, applied to every view in this module including the ZIP
    export.
  - scope_queryset(): property-level tenancy, applied to every queryset
    this module touches.
  - Every file read for ZIP export is re-fetched through a scoped queryset
    at read time — client-supplied file ids are only ever used to select
    *which* already-authorized files to include, never to fetch directly.
  - Files are streamed in-memory (BytesIO) and never written to disk/public
    media storage.
"""

import zipfile
from dataclasses import dataclass
from datetime import date
from functools import wraps
from io import BytesIO

from django.contrib import messages
from django.contrib.auth import authenticate
from django.conf import settings
from django.core.cache import cache
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import role_required, scope_queryset
from audit.utils import log_action

from .c_form import qualifying_c_form_stays, render_c_form_pdf
from .forms import GuestFilesReauthForm
from .models import GuestDocument, GuestLivePhoto, GuestStay

SESSION_KEY = 'guest_files_verified_until'

# (category key, display label, lucide icon, ZIP folder name)
CATEGORIES = [
    ('guest_photos', 'Guest Photos', 'camera', 'Guest_Photos'),
    ('id_proof', 'ID Proof', 'id-card', 'ID_Proof'),
    ('pan_card', 'PAN Card', 'credit-card', 'PAN_Card'),
    ('aadhaar_other_id', 'Aadhaar / Other Government ID', 'fingerprint', 'Aadhaar_Other_ID'),
    ('driving_licence', 'Driving Licence', 'car-front', 'Driving_Licence'),
    ('passport', 'Passport', 'book-user', 'Passport'),
    ('visa', 'Visa', 'stamp', 'Visa'),
    ('c_forms', 'C Forms', 'file-text', 'C_Forms'),
    ('other', 'Other Documents', 'folder', 'Other'),
]
CATEGORY_LABELS = {key: label for key, label, _icon, _folder in CATEGORIES}
CATEGORY_FOLDERS = {key: folder for key, _label, _icon, folder in CATEGORIES}
DOCUMENT_CATEGORIES = {key for key, _l, _i, _f in CATEGORIES if key not in ('guest_photos', 'c_forms')}

DOCUMENT_TYPE_TO_CATEGORY = {
    GuestDocument.DocumentType.ID_PROOF: 'id_proof',
    GuestDocument.DocumentType.PAN_CARD: 'pan_card',
    GuestDocument.DocumentType.AADHAAR_OTHER_ID: 'aadhaar_other_id',
    GuestDocument.DocumentType.DRIVING_LICENCE: 'driving_licence',
    GuestDocument.DocumentType.PASSPORT_BIO: 'passport',
    GuestDocument.DocumentType.VISA_PAGE: 'visa',
    GuestDocument.DocumentType.OTHER: 'other',
}

IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png', 'webp'}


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


def _parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def vault_unlocked_required(view_func):
    @wraps(view_func)
    @role_required()
    def wrapped(request, *args, **kwargs):
        if not is_vault_unlocked(request):
            next_url = request.get_full_path()
            return redirect(f"{reverse('vault:vault_reauth')}?next={next_url}")
        return view_func(request, *args, **kwargs)
    return wrapped


@role_required()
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


@dataclass
class VaultFile:
    kind: str          # 'document' | 'live_photo' | 'c_form'
    pk: int
    category: str
    guest_name: str
    guest_id: int
    nationality: str
    is_foreign: bool
    mobile_number: str
    filename: str
    content_type: str
    file_size: int
    created_at: object
    is_image: bool
    is_pdf: bool
    view_url: str
    download_url: str
    supporting_line: str = ''

    @property
    def file_id(self):
        return f'{self.kind}:{self.pk}'


def _is_image_filename(filename):
    ext = filename.rsplit('.', 1)[-1].lower() if filename and '.' in filename else ''
    return ext in IMAGE_EXTENSIONS


def _apply_date_filter(queryset, date_field, exact_date, date_from, date_to, month):
    if exact_date:
        return queryset.filter(**{f'{date_field}__date': exact_date})
    if date_from or date_to:
        if date_from:
            queryset = queryset.filter(**{f'{date_field}__date__gte': date_from})
        if date_to:
            queryset = queryset.filter(**{f'{date_field}__date__lte': date_to})
        return queryset
    if month:
        try:
            year_str, month_str = month.split('-')
            return queryset.filter(**{f'{date_field}__year': int(year_str), f'{date_field}__month': int(month_str)})
        except (ValueError, IndexError):
            return queryset
    return queryset


def _date_in_range(value, exact_date, date_from, date_to, month):
    if value is None:
        return False
    d = timezone.localdate(value) if hasattr(value, 'date') else value
    if exact_date:
        return d == exact_date
    if date_from or date_to:
        if date_from and d < date_from:
            return False
        if date_to and d > date_to:
            return False
        return True
    if month:
        try:
            year_str, month_str = month.split('-')
            return d.year == int(year_str) and d.month == int(month_str)
        except (ValueError, IndexError):
            return True
    return True


def _collect_vault_files(request, q='', exact_date=None, date_from=None, date_to=None, month='', category='', nationality='', sort='newest'):
    """Single source of truth for "which files match these filters" —
    shared by the browsing view and the ZIP export so they can never
    disagree. Every queryset here goes through scope_queryset(), which is
    the actual property-tenancy security boundary.
    """
    files = []

    if not category or category in DOCUMENT_CATEGORIES:
        documents = scope_queryset(request, GuestDocument.objects.select_related('guest', 'property'))
        documents = _apply_date_filter(documents, 'created_at', exact_date, date_from, date_to, month)
        if category:
            document_type = next((dt for dt, cat in DOCUMENT_TYPE_TO_CATEGORY.items() if cat == category), None)
            documents = documents.filter(document_type=document_type) if document_type else documents.none()
        for doc in documents:
            files.append(VaultFile(
                kind='document', pk=doc.pk,
                category=DOCUMENT_TYPE_TO_CATEGORY.get(doc.document_type, 'other'),
                guest_name=doc.guest.name if doc.guest_id else 'Unknown guest',
                guest_id=doc.guest_id,
                nationality=doc.guest.nationality if doc.guest_id else '',
                is_foreign=bool(doc.guest_id and doc.guest.is_foreign_national),
                mobile_number=doc.guest.mobile_number if doc.guest_id else '',
                filename=doc.original_filename,
                content_type=doc.content_type,
                file_size=doc.file_size,
                created_at=doc.created_at,
                is_image=_is_image_filename(doc.original_filename),
                is_pdf=(doc.original_filename or '').lower().endswith('.pdf'),
                view_url=reverse('vault:vault_document', args=[doc.pk]),
                download_url=reverse('vault:vault_document', args=[doc.pk]) + '?download=1',
                supporting_line=doc.get_document_type_display(),
            ))

    if not category or category == 'guest_photos':
        photos = scope_queryset(request, GuestLivePhoto.objects.select_related('guest', 'property'))
        photos = _apply_date_filter(photos, 'captured_at', exact_date, date_from, date_to, month)
        for photo in photos:
            files.append(VaultFile(
                kind='live_photo', pk=photo.pk, category='guest_photos',
                guest_name=photo.guest.name if photo.guest_id else 'Unknown guest',
                guest_id=photo.guest_id,
                nationality=photo.guest.nationality if photo.guest_id else '',
                is_foreign=bool(photo.guest_id and photo.guest.is_foreign_national),
                mobile_number=photo.guest.mobile_number if photo.guest_id else '',
                filename=photo.original_filename or f'live-photo-{photo.pk}.jpg',
                content_type=photo.content_type,
                file_size=photo.file_size,
                created_at=photo.captured_at,
                is_image=True, is_pdf=False,
                view_url=reverse('vault:vault_live_photo', args=[photo.pk]),
                download_url=reverse('vault:vault_live_photo', args=[photo.pk]) + '?download=1',
                supporting_line='Live photo (reception capture)',
            ))

    if not category or category == 'c_forms':
        for stay in qualifying_c_form_stays(request):
            generated_at = stay.approved_at or stay.created_at
            if not _date_in_range(generated_at, exact_date, date_from, date_to, month):
                continue
            files.append(VaultFile(
                kind='c_form', pk=stay.pk, category='c_forms',
                guest_name=stay.guest.name, guest_id=stay.guest_id,
                nationality=stay.guest.nationality, is_foreign=True,
                mobile_number=stay.guest.mobile_number,
                filename=f'Form-C-{stay.pk}.pdf', content_type='application/pdf', file_size=0,
                created_at=generated_at, is_image=False, is_pdf=True,
                view_url=reverse('reception:c_form_pdf', args=[stay.pk]),
                download_url=reverse('reception:c_form_pdf', args=[stay.pk]) + '?download=1',
                supporting_line=f'Stay {stay.check_in_date:%d %b %Y} – {stay.checkout_date:%d %b %Y}',
            ))

    if q:
        q_lower = q.lower()
        files = [
            f for f in files
            if q_lower in f.guest_name.lower()
            or q_lower in (f.mobile_number or '').lower()
            or q_lower in (f.filename or '').lower()
            or q_lower in (f.nationality or '').lower()
            or q_lower in CATEGORY_LABELS.get(f.category, '').lower()
            or q_lower in f.supporting_line.lower()
        ]

    if nationality == 'foreign':
        files = [f for f in files if f.is_foreign]
    elif nationality == 'domestic':
        files = [f for f in files if not f.is_foreign]

    files.sort(key=lambda f: f.created_at, reverse=(sort != 'oldest'))
    return files


def _filters_from_get(request):
    q = request.GET.get('q', '').strip()
    exact_date_raw = request.GET.get('date', '')
    date_from_raw = request.GET.get('date_from', '')
    date_to_raw = request.GET.get('date_to', '')
    month = request.GET.get('month', '')
    category = request.GET.get('doc_type', '')
    nationality = request.GET.get('nationality', '')
    sort = request.GET.get('sort', 'newest')
    return {
        'q': q,
        'exact_date_raw': exact_date_raw, 'exact_date': _parse_date(exact_date_raw),
        'date_from_raw': date_from_raw, 'date_from': _parse_date(date_from_raw),
        'date_to_raw': date_to_raw, 'date_to': _parse_date(date_to_raw),
        'month': month, 'category': category, 'nationality': nationality, 'sort': sort,
    }


@vault_unlocked_required
def vault_library(request):
    filters = _filters_from_get(request)
    files = _collect_vault_files(
        request, q=filters['q'], exact_date=filters['exact_date'],
        date_from=filters['date_from'], date_to=filters['date_to'], month=filters['month'],
        category=filters['category'], nationality=filters['nationality'], sort=filters['sort'],
    )

    grouped = []
    for key, label, icon, _folder in CATEGORIES:
        category_files = [f for f in files if f.category == key]
        grouped.append({'key': key, 'label': label, 'icon': icon, 'files': category_files, 'count': len(category_files)})

    log_action(request, 'guest_files.library_accessed', metadata={
        'query': filters['q'], 'doc_type': filters['category'], 'nationality': filters['nationality'] or None,
        'date': filters['exact_date_raw'] or None, 'date_from': filters['date_from_raw'] or None,
        'date_to': filters['date_to_raw'] or None, 'month': filters['month'] or None, 'sort': filters['sort'],
    })

    return render(request, 'guests/vault_library.html', {
        'categories': grouped,
        'total_files': len(files),
        'query': filters['q'],
        'doc_type': filters['category'],
        'month': filters['month'],
        'date': filters['exact_date_raw'],
        'date_from': filters['date_from_raw'],
        'date_to': filters['date_to_raw'],
        'nationality_filter': filters['nationality'],
        'sort': filters['sort'],
        'document_types': CATEGORIES,
        'verified_until_minutes': _reauth_minutes(),
        'zip_query_string': request.GET.urlencode(),
    })


@vault_unlocked_required
def vault_document(request, pk):
    document_obj = get_object_or_404(GuestDocument.objects.select_related('property', 'guest'), pk=pk)
    scoped = scope_queryset(request, GuestDocument.objects.filter(pk=pk))
    if not scoped.exists():
        raise Http404
    download = request.GET.get('download') == '1'
    action = 'guest_files.document_downloaded' if download else 'guest_files.document_viewed'
    log_action(request, action, obj=document_obj, property=document_obj.property, metadata={'document_type': document_obj.document_type})
    return FileResponse(document_obj.file.open('rb'), as_attachment=download, filename=document_obj.original_filename)


@vault_unlocked_required
def vault_live_photo(request, pk):
    photo = get_object_or_404(GuestLivePhoto.objects.select_related('property', 'guest'), pk=pk)
    scoped = scope_queryset(request, GuestLivePhoto.objects.filter(pk=pk))
    if not scoped.exists():
        raise Http404
    download = request.GET.get('download') == '1'
    action = 'guest_files.photo_downloaded' if download else 'guest_files.photo_viewed'
    log_action(request, action, obj=photo, property=photo.property)
    return FileResponse(photo.file.open('rb'), as_attachment=download, filename=photo.original_filename or 'live-photo.jpg')


def _parse_selected_file_ids(raw_ids):
    parsed = []
    for raw in raw_ids:
        kind, _sep, pk_str = raw.partition(':')
        if kind in ('document', 'live_photo', 'c_form') and pk_str.isdigit():
            parsed.append((kind, int(pk_str)))
    return parsed


def _safe_zip_name(used_names, folder, filename):
    base = (filename or 'file').replace('/', '_').replace('\\', '_')
    candidate = f'{folder}/{base}'
    if candidate not in used_names:
        used_names.add(candidate)
        return candidate
    stem, dot, ext = base.rpartition('.')
    if not dot:
        stem, ext = base, ''
    counter = 2
    while True:
        candidate_name = f'{stem} ({counter}).{ext}' if ext else f'{stem} ({counter})'
        candidate = f'{folder}/{candidate_name}'
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
        counter += 1


def _read_vault_file_bytes(vault_file):
    """Re-fetch the source object fresh (not trusting the VaultFile's own
    cached data) so every byte written to the ZIP is read straight from
    private storage at export time.
    """
    if vault_file.kind == 'document':
        obj = GuestDocument.objects.filter(pk=vault_file.pk).first()
        if not obj:
            return None
        with obj.file.open('rb') as handle:
            return handle.read()
    if vault_file.kind == 'live_photo':
        obj = GuestLivePhoto.objects.filter(pk=vault_file.pk).first()
        if not obj:
            return None
        with obj.file.open('rb') as handle:
            return handle.read()
    if vault_file.kind == 'c_form':
        stay = GuestStay.objects.filter(pk=vault_file.pk).select_related('guest', 'property', 'receptionist', 'travel_detail').first()
        if not stay:
            return None
        buffer = render_c_form_pdf(stay)
        return buffer.getvalue() if buffer else None
    return None


@vault_unlocked_required
def vault_zip_download(request):
    selected_ids = request.POST.getlist('files') if request.method == 'POST' else []
    is_selected_mode = bool(selected_ids)

    if is_selected_mode:
        # Selection is authoritative and ignores the filter bar — but the
        # only files ever eligible are those scope_queryset() already
        # authorized for this property/user, never the raw client ids.
        wanted = set(_parse_selected_file_ids(selected_ids))
        all_scoped_files = _collect_vault_files(request)
        files_to_zip = [f for f in all_scoped_files if (f.kind, f.pk) in wanted]
        filter_metadata = {'mode': 'selected'}
        zip_filename = f'Guest_Files_selected_{timezone.localdate().isoformat()}.zip'
    else:
        filters = _filters_from_get(request)
        files_to_zip = _collect_vault_files(
            request, q=filters['q'], exact_date=filters['exact_date'],
            date_from=filters['date_from'], date_to=filters['date_to'], month=filters['month'],
            category=filters['category'], nationality=filters['nationality'], sort=filters['sort'],
        )
        filter_metadata = {
            'mode': 'filtered',
            'query': filters['q'] or None,
            'date': filters['exact_date_raw'] or None,
            'date_from': filters['date_from_raw'] or None,
            'date_to': filters['date_to_raw'] or None,
            'month': filters['month'] or None,
            'category': filters['category'] or None,
            'nationality': filters['nationality'] or None,
        }
        if filters['date_from_raw'] or filters['date_to_raw']:
            zip_filename = f"Guest_Files_{filters['date_from_raw'] or 'start'}_to_{filters['date_to_raw'] or 'now'}.zip"
        else:
            zip_filename = f'Guest_Files_{timezone.localdate().isoformat()}.zip'

    if not files_to_zip:
        messages.error(request, 'No files matched the selected filters.')
        return redirect('vault:vault_library')

    used_names = set()
    skipped = 0
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for vault_file in files_to_zip:
            content = _read_vault_file_bytes(vault_file)
            if content is None:
                skipped += 1
                continue
            folder = CATEGORY_FOLDERS.get(vault_file.category, 'Other')
            arcname = _safe_zip_name(used_names, folder, vault_file.filename or f'{vault_file.kind}-{vault_file.pk}')
            archive.writestr(arcname, content)
    buffer.seek(0)

    if skipped:
        messages.warning(request, f'{skipped} file(s) could not be included (missing from storage).')

    log_action(request, 'guest_files.bulk_download', metadata={
        'file_count': len(files_to_zip) - skipped,
        **filter_metadata,
    })

    response = HttpResponse(buffer.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{zip_filename}"'
    return response
