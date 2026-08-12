"""Form C (India FRRO "Arrival Report of Foreigner in Hotel") generation.

Public API:
    validate_c_form_completeness(session_or_stay) -> (is_complete, missing_field_labels)
    build_c_form_context(stay)                    -> dict of every Form C field
    render_c_form_pdf(stay)                       -> BytesIO of the PDF, or None if reportlab is missing
    c_form_pdf(request, pk)                       -> Django view, PDF response

validate_c_form_completeness() is the single source of truth for "is this
guest's Form C data complete" — imported both by the guest-facing review
step (guests/views.py) and by the approval hard-gate (guests/services.py),
so the two can never drift out of sync.

render_c_form_pdf() is the single source of truth for the actual PDF bytes
— imported both by the c_form_pdf view and by the Guest Files vault's ZIP
export (guests/vault_views.py), so there is exactly one Form C generator.
"""

from io import BytesIO

from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from accounts.permissions import Role, role_required, scope_queryset
from audit.utils import log_action

from .countries import PURPOSE_OF_VISIT_C_FORM_CHOICES
from .models import GuestCheckinSession, GuestDocument, GuestStay

RECEPTION_ROLES = (Role.RECEPTIONIST,)

REQUIRED_TRAVEL_FIELDS = [
    ('passport_number', 'Passport number'),
    ('passport_place_of_issue', 'Passport place of issue'),
    ('passport_issue_date', 'Passport issue date'),
    ('passport_expiry_date', 'Passport expiry date'),
    ('visa_number', 'Visa number'),
    ('visa_issue_date', 'Visa issue date'),
    ('visa_expiry_date', 'Visa expiry date'),
    ('visa_type', 'Visa type'),
    ('arrived_from', 'Arrived from'),
    ('date_of_arrival_in_india', 'Date of arrival in India'),
    ('purpose_of_visit_c_form', 'Purpose of visit'),
]


def _scoped_stays(request):
    return scope_queryset(request, GuestStay.objects.select_related('guest', 'property', 'bed', 'bed__room'))


def qualifying_c_form_stays(request):
    """Stays whose Form C is complete enough to hand to FRRO — the set the
    Guest Files vault's "C Forms" category and ZIP export both draw from.
    Reuses the exact same completeness gate as approval/review, so the
    vault never lists a stay that couldn't actually produce a full form.
    """
    stays = _scoped_stays(request).select_related('guest', 'property', 'receptionist', 'travel_detail').filter(
        guest__is_foreign_national=True,
    )
    return [stay for stay in stays if stay.guest.requires_c_form and validate_c_form_completeness(stay)[0]]


def _resolve_session_and_stay(session_or_stay):
    if isinstance(session_or_stay, GuestCheckinSession):
        return session_or_stay, getattr(session_or_stay, 'stay', None)
    stay = session_or_stay
    return getattr(stay, 'session', None), stay


def validate_c_form_completeness(session_or_stay):
    """Return (is_complete: bool, missing_field_labels: list[str])."""
    session, stay = _resolve_session_and_stay(session_or_stay)
    missing = []

    guest = (stay.guest if stay else None) or (session.guest if session else None)
    if guest is None:
        return False, ['Guest details']
    if not guest.date_of_birth:
        missing.append('Date of birth')
    if not guest.address:
        missing.append('Home address')

    travel_detail = getattr(stay, 'travel_detail', None) if stay else None
    if travel_detail is None and session is not None:
        travel_detail = session.travel_detail.order_by('-created_at').first()

    if travel_detail is None:
        missing.append('Passport & visa details')
    else:
        for field_name, label in REQUIRED_TRAVEL_FIELDS:
            if not getattr(travel_detail, field_name):
                missing.append(label)
        if stay is not None:
            if travel_detail.passport_expiry_date and travel_detail.passport_expiry_date <= stay.checkout_date:
                missing.append('Passport valid beyond checkout date')
            if travel_detail.visa_expiry_date and travel_detail.visa_expiry_date < stay.checkout_date:
                missing.append('Visa valid through checkout date')

    if session is not None:
        documents = session.documents
    else:
        documents = GuestDocument.objects.none()
    if not documents.filter(document_type=GuestDocument.DocumentType.PASSPORT_BIO).exists():
        missing.append('Passport photo upload')
    if not documents.filter(document_type=GuestDocument.DocumentType.VISA_PAGE).exists():
        missing.append('Visa photo upload')

    return (len(missing) == 0), missing


def build_c_form_context(stay):
    """Assemble every Form C field from stored Dormer data. Pure — no request/response coupling."""
    from .models import GuestLivePhoto

    guest = stay.guest
    property_obj = stay.property
    travel_detail = getattr(stay, 'travel_detail', None)
    session = getattr(stay, 'session', None)
    is_complete, missing_fields = validate_c_form_completeness(stay)

    live_photo = GuestLivePhoto.objects.filter(guest=guest, property=property_obj).order_by('-captured_at').first()
    if not live_photo and session:
        live_photo = session.live_photos.order_by('-captured_at').first()

    purpose_value = travel_detail.purpose_of_visit_c_form if travel_detail else ''
    purpose_label = dict(PURPOSE_OF_VISIT_C_FORM_CHOICES).get(purpose_value, '')

    manager_name = ''
    if stay.receptionist:
        manager_name = stay.receptionist.get_full_name() or stay.receptionist.get_username()

    return {
        'stay': stay,
        'guest': guest,
        'property': property_obj,
        'travel_detail': travel_detail,
        'live_photo': live_photo,
        'missing_fields': missing_fields,
        'is_complete': is_complete,
        'hotel_name': property_obj.name,
        'hotel_address': property_obj.address,
        'hotel_phone': property_obj.phone,
        'guest_name': guest.name if guest else '',
        'date_of_birth': guest.date_of_birth if guest else None,
        'home_address': guest.address if guest else '',
        'india_reference_address': (getattr(travel_detail, 'india_reference_address', '') or property_obj.address),
        'nationality': guest.nationality if guest else '',
        'passport_number': getattr(travel_detail, 'passport_number', ''),
        'passport_place_of_issue': getattr(travel_detail, 'passport_place_of_issue', ''),
        'passport_issue_date': getattr(travel_detail, 'passport_issue_date', None),
        'passport_expiry_date': getattr(travel_detail, 'passport_expiry_date', None),
        'visa_number': getattr(travel_detail, 'visa_number', ''),
        'visa_issue_date': getattr(travel_detail, 'visa_issue_date', None),
        'visa_expiry_date': getattr(travel_detail, 'visa_expiry_date', None),
        'visa_type': getattr(travel_detail, 'visa_type', ''),
        'visa_place_of_issue': getattr(travel_detail, 'visa_place_of_issue', ''),
        'arrived_from': getattr(travel_detail, 'arrived_from', ''),
        'date_of_arrival_in_india': getattr(travel_detail, 'date_of_arrival_in_india', None),
        'date_of_arrival_in_hotel': stay.check_in_date,
        'time_of_arrival': session.created_at if session else None,
        'duration_of_stay_days': stay.stay_nights,
        'employed_in_india': getattr(travel_detail, 'employed_in_india', False),
        'purpose_of_visit_label': purpose_label,
        'purpose_of_visit_value': purpose_value,
        'next_destination': getattr(travel_detail, 'next_destination', ''),
        'contact_phone': guest.mobile_number if guest else '',
        'manager_name': manager_name,
    }


def _fit_size(p, text, max_width, font, base_size, min_size=6):
    """Shrink font size until *text* fits max_width, down to a floor."""
    size = base_size
    while size > min_size and p.stringWidth(text, font, size) > max_width:
        size -= 0.5
    return size


def _wrap_two(p, value, font, size, first_width, full_width):
    """Split a long value into (short first-line chunk, continuation-line chunk).

    Used for the three fields (1, 5, 6) that have a full-width blank
    continuation line beneath them in the reference form, so a long address
    doesn't collide with the next field instead of silently overflowing.
    """
    if not value:
        return '', ''
    value = str(value)
    if p.stringWidth(value, font, size) <= first_width:
        return value, ''
    words = value.split(' ')
    first, rest = '', value
    acc = ''
    for index, word in enumerate(words):
        candidate = f'{acc} {word}'.strip()
        if p.stringWidth(candidate, font, size) <= first_width:
            acc = candidate
        else:
            first, rest = acc, ' '.join(words[index:])
            break
    else:
        first, rest = acc, ''
    if not first:
        rest = value
    if p.stringWidth(rest, font, size) > full_width:
        while rest and p.stringWidth(rest + '…', font, size) > full_width:
            rest = rest[:-1]
        if rest:
            rest += '…'
    return first, rest


def _format_value(value):
    if value in (None, '', False):
        return ''
    if hasattr(value, 'strftime'):
        return value.strftime('%d %b %Y')
    if value is True:
        return 'Yes'
    return str(value)


def render_c_form_pdf(stay):
    """Render Form C / Form III as a print-ready A4 PDF reproducing the
    official government layout (see the reference image in the project's
    design notes) — same field order/numbering, photograph box, purpose
    checklist and signature block as the real paper form, filled in with
    the stay's actual stored data rather than a redesigned dashboard-style
    document.

    Returns a seeked-to-0 BytesIO of the PDF, or None if reportlab isn't
    installed — callers decide how to surface that (redirect+message for
    the interactive view, skip-and-count for the ZIP export).
    """
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen import canvas
    except ImportError:
        return None

    ctx = build_c_form_context(stay)

    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4

    LEFT = 50
    RIGHT = width - 50
    FONT = 'Times-Roman'
    FONT_BOLD = 'Times-Bold'
    FIELD_SIZE = 10

    def field_line(y, number, label, value, size=FIELD_SIZE, colon=True, right=RIGHT):
        """One reference-style field: '<n>. <label> :' + a line to the right
        margin, with the value's text sitting on that line — exactly the
        "numbered label + long horizontal line" shape of the paper form.
        """
        label_text = f'{number}. {label}' + (' :' if colon else '')
        p.setFont(FONT, size)
        p.drawString(LEFT, y, label_text)
        line_start = LEFT + p.stringWidth(label_text, FONT, size) + 6
        p.line(line_start, y - 2, right, y - 2)
        text = _format_value(value)
        if text:
            fit_size = _fit_size(p, text, right - line_start - 8, FONT, size)
            p.setFont(FONT, fit_size)
            p.drawString(line_start + 4, y, text)
        return y - 16

    def field_line_wrapped(y, number, label, value, size=FIELD_SIZE, right=RIGHT):
        """Variant for fields 1/5/6, which carry a full-width blank
        continuation line beneath them in the reference (for long addresses)
        followed by a horizontal rule separating that block from the next.
        Field 1 passes a narrower *right* so its lines stop at the
        photograph box's left edge instead of running underneath it.
        """
        label_text = f'{number}. {label} :'
        p.setFont(FONT, size)
        p.drawString(LEFT, y, label_text)
        line_start = LEFT + p.stringWidth(label_text, FONT, size) + 6
        p.line(line_start, y - 2, right, y - 2)
        y -= 16
        first, rest = _wrap_two(p, _format_value(value), FONT, size, right - line_start - 8, right - LEFT - 8)
        if first:
            p.setFont(FONT, size)
            p.drawString(line_start + 4, y + 16, first)
        p.line(LEFT, y - 2, right, y - 2)
        if rest:
            p.setFont(FONT, size)
            p.drawString(LEFT + 4, y, rest)
        y -= 12
        p.line(LEFT, y, right, y)
        return y - 16

    # ── Title block ──
    y = height - 45
    p.setFont(FONT_BOLD, 20)
    p.drawCentredString(width / 2, y, 'FORM C')
    y -= 16
    p.setFont(FONT, 9)
    p.drawCentredString(width / 2, y, '(See rule 14)')
    y -= 16
    p.setFont(FONT_BOLD, 13)
    p.drawCentredString(width / 2, y, 'ARRIVAL REPORT OF FOREIGNER IN HOTEL')
    y -= 15
    p.setFont(FONT, 10)
    p.drawCentredString(width / 2, y, '(TO BE COMPLETED IN DUPLICATE)')
    y -= 16

    # ── Photograph box, top right — same position/proportions as the reference ──
    photo_w, photo_h = 95, 118
    photo_x = RIGHT - photo_w
    photo_y = (height - 45) - photo_h + 6
    p.rect(photo_x, photo_y, photo_w, photo_h)
    live_photo = ctx['live_photo']
    drew_photo = False
    if live_photo:
        try:
            live_photo.file.open('rb')
            image_reader = ImageReader(live_photo.file)
            p.drawImage(image_reader, photo_x, photo_y, width=photo_w, height=photo_h, preserveAspectRatio=True, anchor='c')
            drew_photo = True
        except Exception:
            drew_photo = False
        finally:
            try:
                live_photo.file.close()
            except Exception:
                pass
    if not drew_photo:
        p.setFont(FONT_BOLD, 8)
        p.drawCentredString(photo_x + photo_w / 2, photo_y + photo_h / 2 + 10, 'PHOTOGRAPH')
        p.drawCentredString(photo_x + photo_w / 2, photo_y + photo_h / 2, 'OF')
        p.drawCentredString(photo_x + photo_w / 2, photo_y + photo_h / 2 - 10, 'FOREIGNER')

    # Reserve one fixed line for the incomplete-draft flag so field 1 always
    # starts at the same y regardless of status (keeps the layout stable).
    y -= 6
    if not ctx['is_complete']:
        p.setFillColorRGB(0.75, 0.1, 0.1)
        p.setFont(FONT_BOLD, 9)
        p.drawString(LEFT, y, 'DRAFT — INCOMPLETE, DO NOT SUBMIT TO FRRO')
        p.setFillColorRGB(0, 0, 0)
    y -= 16

    # ── Fields 1-26, same order/numbering as the reference ──
    # Field 1's label itself wraps onto two lines in the reference (it's
    # the longest label on the form) — hardcoded here, same as the paper
    # form's own line break, so the text naturally clears the photograph
    # box instead of running underneath it.
    right1 = photo_x - 10
    p.setFont(FONT, FIELD_SIZE)
    p.drawString(LEFT, y, '1. Name and address of Hotel or other premises where')
    y -= 14
    label2 = 'accommodation has been provided for reward/on payment :'
    p.drawString(LEFT, y, label2)
    line_start = LEFT + p.stringWidth(label2, FONT, FIELD_SIZE) + 6
    p.line(line_start, y - 2, right1, y - 2)
    y -= 16
    hotel_value = f'{ctx["hotel_name"]}, {ctx["hotel_address"]}'
    first, rest = _wrap_two(p, hotel_value, FONT, FIELD_SIZE, right1 - line_start - 8, right1 - LEFT - 8)
    if first:
        p.setFont(FONT, FIELD_SIZE)
        p.drawString(line_start + 4, y + 16, first)
    p.line(LEFT, y - 2, right1, y - 2)
    if rest:
        p.setFont(FONT, FIELD_SIZE)
        p.drawString(LEFT + 4, y, rest)
    y -= 12
    p.line(LEFT, y, RIGHT, y)
    y -= 16
    y = field_line(y, 2, 'Phone No. / Mobile No. Of Hotel / Place of stay', ctx['hotel_phone'])
    y = field_line(y, 3, 'Name of the foreign visitor in full (as given in passport)', ctx['guest_name'])
    y = field_line(y, 4, 'Date of Birth', ctx['date_of_birth'])
    y = field_line_wrapped(y, 5, 'Address in country where residing / permanently', ctx['home_address'])
    y = field_line_wrapped(y, 6, 'Address / reference in India', ctx['india_reference_address'])
    y = field_line(y, 7, 'Nationality', ctx['nationality'])
    y = field_line(y, 8, 'Passport No', ctx['passport_number'])
    y = field_line(y, 9, 'Place of issue of Passport', ctx['passport_place_of_issue'])
    y = field_line(y, 10, 'Date of issue of Passport', ctx['passport_issue_date'])
    y = field_line(y, 11, 'Valid till', ctx['passport_expiry_date'])
    y = field_line(y, 12, 'Visa No', ctx['visa_number'])
    y = field_line(y, 13, 'Date of Issue', ctx['visa_issue_date'])
    y = field_line(y, 14, 'Valid Till', ctx['visa_expiry_date'])
    y = field_line(y, 15, 'Type of visa', ctx['visa_type'], colon=False)
    y = field_line(y, 16, 'Place of issue', ctx['visa_place_of_issue'])
    y = field_line(y, 17, 'Arrived from', ctx['arrived_from'])
    y = field_line(y, 18, 'Date of arrival in India', ctx['date_of_arrival_in_india'])
    y = field_line(y, 19, 'Date of arrival in Hotel', ctx['date_of_arrival_in_hotel'])
    y = field_line(y, 20, 'Time of arrival', ctx['time_of_arrival'].strftime('%H:%M') if ctx['time_of_arrival'] else '')
    y = field_line(y, 21, 'Intended duration of stay in hotel (No. of days)', ctx['duration_of_stay_days'])
    y = field_line(y, 22, 'Whether employed in India', 'Yes' if ctx['employed_in_india'] else 'No')

    # ── 23. Purpose of Visit — same running-text checklist as the reference,
    # wrapped across two lines; the guest's actual selection is bolded
    # rather than marked with an added symbol, so the list itself stays
    # visually identical to the blank reference form. ──
    label_text = '23. Purpose of Visit ( / )'
    p.setFont(FONT, FIELD_SIZE)
    p.drawString(LEFT, y, label_text)
    line_start = LEFT + p.stringWidth(label_text, FONT, FIELD_SIZE) + 10
    p.line(line_start, y - 2, RIGHT, y - 2)
    if ctx['purpose_of_visit_label']:
        p.setFont(FONT_BOLD, FIELD_SIZE)
        p.drawString(line_start + 4, y, ctx['purpose_of_visit_label'])
    y -= 16

    checklist_size = 8
    indent = LEFT + 12
    cursor_x, cursor_y = indent, y
    for choice_value, choice_label in PURPOSE_OF_VISIT_C_FORM_CHOICES:
        is_selected = choice_value == ctx['purpose_of_visit_value']
        item_font = FONT_BOLD if is_selected else FONT
        separator = '.  '
        item_width = p.stringWidth(choice_label, item_font, checklist_size) + p.stringWidth(separator, FONT, checklist_size)
        if cursor_x + item_width > RIGHT and cursor_x > indent:
            cursor_x = indent
            cursor_y -= 11
        p.setFont(item_font, checklist_size)
        p.drawString(cursor_x, cursor_y, choice_label)
        label_width = p.stringWidth(choice_label, item_font, checklist_size)
        if is_selected:
            p.line(cursor_x, cursor_y - 1.5, cursor_x + label_width, cursor_y - 1.5)
        p.setFont(FONT, checklist_size)
        p.drawString(cursor_x + label_width, cursor_y, separator)
        cursor_x += item_width
    y = cursor_y - 18

    y = field_line(y, 24, 'Next destination / proceed to', ctx['next_destination'])
    y = field_line(y, 25, 'Contact phone no', ctx['contact_phone'])
    y = field_line(y, 26, 'In country where permanently residing', ctx['home_address'])

    # ── Compliance note ──
    y -= 8
    p.setFont(FONT_BOLD, 8.5)
    p.drawString(LEFT, y, 'Note :')
    note_bold_width = p.stringWidth('Note : ', FONT_BOLD, 8.5)
    p.setFont(FONT, 8.5)
    p.drawString(LEFT + note_bold_width, y, '- Please ensure that no column is left blank / incomplete')
    y -= 12
    p.drawString(LEFT, y, 'In case web camera / digital camera is not available, a photocopy of the photograph in passport may be enclosed.')
    y -= 32

    # ── Signature block — Manager's Signature above; Guest Signature (left)
    # and Name (right) on the row below, matching the reference exactly. ──
    p.setFont(FONT, 9)
    p.drawString(width - 220, y, "Manager's Signature :")
    p.line(width - 110, y - 2, RIGHT, y - 2)
    y -= 22
    p.drawString(LEFT, y, 'Guest Signature :')
    p.line(LEFT + 75, y - 2, LEFT + 260, y - 2)
    p.drawString(width - 220, y, 'Name :')
    p.setFont(FONT, 9)
    p.line(width - 175, y - 2, RIGHT, y - 2)
    if ctx['manager_name']:
        p.setFont(FONT, 9)
        p.drawString(width - 172, y, ctx['manager_name'])

    p.showPage()
    p.save()
    buffer.seek(0)
    return buffer


@role_required(*RECEPTION_ROLES)
def c_form_pdf(request, pk):
    stay = get_object_or_404(_scoped_stays(request), pk=pk)
    buffer = render_c_form_pdf(stay)
    if buffer is None:
        from django.contrib import messages
        from django.shortcuts import redirect
        messages.error(request, 'PDF generation library not installed.')
        return redirect('reception:stay_detail', pk=pk)

    as_attachment = request.GET.get('download') == '1'
    log_action(request, 'guest.c_form_generated', obj=stay, property=stay.property, metadata={'download': as_attachment})
    return FileResponse(buffer, as_attachment=as_attachment, filename=f'Form-C-{stay.pk}.pdf')
