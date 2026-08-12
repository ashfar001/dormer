"""AI-assisted passport bio-page extraction — optional convenience entry
method for the international guest check-in wizard.

Public API:
    extract_passport_data(image_bytes, content_type) -> PassportScanResult
    check_passport_scan_rate_limit(session)          -> (allowed, error_message | None)

Design constraints (see plan doc for the full rationale):
  - Guests always confirm/edit the result before anything is saved; nothing
    here writes to the database or makes any eligibility/approval decision.
  - Every failure mode (feature disabled, missing config, network error,
    timeout, malformed provider response) is caught internally and returned
    as PassportScanResult(success=False, ...) — this function must never
    raise, so a guest is never blocked by AI unavailability.
  - Only the fields in ALLOWED_FIELDS are ever extracted from the provider's
    response; anything else it returns is discarded immediately.
  - Values are never logged — callers must only log field *names* and
    booleans (see guests/views.py's guest_passport_scan audit call).
  - The provider call is isolated in _call_anthropic_vision() so the rest of
    the app only ever imports extract_passport_data(); swapping providers
    later means changing this one function.
"""

import base64
import logging
from dataclasses import dataclass, field
from datetime import date

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

ALLOWED_FIELDS = (
    'full_name',
    'date_of_birth',
    'nationality',
    'passport_number',
    'passport_place_of_issue',
    'passport_issue_date',
    'passport_expiry_date',
)

_MRZ_WEIGHTS = (7, 3, 1)
_MRZ_CHAR_VALUES = {c: i for i, c in enumerate('0123456789')}
_MRZ_CHAR_VALUES.update({c: i + 10 for i, c in enumerate('ABCDEFGHIJKLMNOPQRSTUVWXYZ')})
_MRZ_CHAR_VALUES['<'] = 0


@dataclass
class FieldExtraction:
    value: str = ''
    confidence: str = 'low'  # 'high' | 'low'
    mrz_verified: bool = False


@dataclass
class PassportScanResult:
    success: bool
    fields: dict = field(default_factory=dict)  # field name -> FieldExtraction
    mrz_validated: bool = False
    error: str = ''


def check_passport_scan_rate_limit(session):
    """Cap scan attempts per check-in session. Mirrors otp_service.check_rate_limit."""
    limit = getattr(settings, 'PASSPORT_SCAN_RATE_LIMIT', 5)
    cache_key = f'passport_scan_rate:{session.pk}'
    current = cache.get(cache_key, 0)
    if current >= limit:
        return False, 'Too many scan attempts. Please enter your details manually.'
    cache.set(cache_key, current + 1, timeout=3600)
    return True, None


def extract_passport_data(image_bytes, content_type):
    if not getattr(settings, 'PASSPORT_SCAN_ENABLED', False):
        return PassportScanResult(success=False, error='Passport scanning is currently unavailable.')

    api_key = getattr(settings, 'ANTHROPIC_API_KEY', '')
    if not api_key:
        return PassportScanResult(success=False, error='Passport scanning is not configured.')

    try:
        raw = _call_anthropic_vision(image_bytes, content_type, api_key)
    except Exception as exc:  # noqa: BLE001 — provider failures must never propagate to the guest flow
        logger.warning('Passport scan extraction failed: %s', type(exc).__name__)
        return PassportScanResult(
            success=False,
            error='Could not read the passport photo. Please try again or enter details manually.',
        )

    if not isinstance(raw, dict):
        return PassportScanResult(success=False, error='Could not read the passport photo. Please enter details manually.')

    fields = {}
    for name in ALLOWED_FIELDS:
        raw_field = raw.get(name)
        if isinstance(raw_field, dict):
            value = str(raw_field.get('value') or '').strip()
            confidence = raw_field.get('confidence') if raw_field.get('confidence') in ('high', 'low') else 'low'
        else:
            value = str(raw_field or '').strip()
            confidence = 'low'
        fields[name] = FieldExtraction(value=value, confidence=confidence)

    if not any(f.value for f in fields.values()):
        return PassportScanResult(
            success=False,
            error='Could not detect passport details in that photo. Please try a clearer photo or enter details manually.',
        )

    mrz_line1 = raw.get('mrz_line1')
    mrz_line2 = raw.get('mrz_line2')
    mrz_validated = _apply_mrz_validation(fields, mrz_line1, mrz_line2) if mrz_line1 and mrz_line2 else False

    return PassportScanResult(success=True, fields=fields, mrz_validated=mrz_validated)


def _call_anthropic_vision(image_bytes, content_type, api_key):
    """Return the provider's raw structured-extraction dict, or {} if it returned nothing usable."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key, timeout=getattr(settings, 'PASSPORT_SCAN_TIMEOUT_SECONDS', 20))
    media_type = content_type if content_type in ('image/jpeg', 'image/png', 'image/webp') else 'image/jpeg'
    image_b64 = base64.b64encode(image_bytes).decode('ascii')

    field_schema = {
        name: {
            'type': 'object',
            'properties': {
                'value': {'type': 'string'},
                'confidence': {'type': 'string', 'enum': ['high', 'low']},
            },
        }
        for name in ALLOWED_FIELDS
    }
    field_schema['mrz_line1'] = {'type': 'string', 'description': 'First MRZ line, verbatim, if visible'}
    field_schema['mrz_line2'] = {'type': 'string', 'description': 'Second MRZ line, verbatim, if visible'}

    response = client.messages.create(
        model=getattr(settings, 'PASSPORT_SCAN_MODEL', 'claude-sonnet-5'),
        max_tokens=1024,
        tools=[{
            'name': 'record_passport_fields',
            'description': 'Record structured fields read from a passport bio-page photo.',
            'input_schema': {'type': 'object', 'properties': field_schema},
        }],
        tool_choice={'type': 'tool', 'name': 'record_passport_fields'},
        messages=[{
            'role': 'user',
            'content': [
                {'type': 'image', 'source': {'type': 'base64', 'media_type': media_type, 'data': image_b64}},
                {'type': 'text', 'text': (
                    'Read this passport bio-page photo and record the fields via the '
                    'record_passport_fields tool. Use an empty value and confidence "low" '
                    'for anything illegible or not visible — never guess. Dates must be '
                    'ISO format YYYY-MM-DD. Include the two MRZ lines verbatim if visible.'
                )},
            ],
        }],
    )
    for block in response.content:
        if getattr(block, 'type', None) == 'tool_use':
            return block.input
    return {}


def _mrz_check_digit(value):
    total = 0
    for index, char in enumerate(value):
        total += _MRZ_CHAR_VALUES.get(char, 0) * _MRZ_WEIGHTS[index % 3]
    return total % 10


def _mrz_date(yymmdd):
    if len(yymmdd) != 6 or not yymmdd.isdigit():
        return None
    yy, mm, dd = int(yymmdd[0:2]), int(yymmdd[2:4]), int(yymmdd[4:6])
    century = 1900 if yy > 50 else 2000
    try:
        return date(century + yy, mm, dd)
    except ValueError:
        return None


def _apply_mrz_validation(fields, line1, line2):
    """Best-effort ICAO 9303 (TD3) check-digit cross-validation.

    Not required by Form C itself — this only upgrades confidence on fields
    that already round-trip cleanly against the MRZ's own check digits, it
    never introduces new data the guest hasn't already seen extracted.
    """
    line2 = (line2 or '').strip().upper().replace(' ', '')
    if len(line2) < 28:
        return False

    verified_any = False

    passport_field, passport_check = line2[0:9], line2[9]
    if passport_check.isdigit() and _mrz_check_digit(passport_field) == int(passport_check):
        mrz_passport_number = passport_field.replace('<', '').strip()
        extracted = fields['passport_number'].value.replace(' ', '').upper()
        if mrz_passport_number and extracted == mrz_passport_number:
            fields['passport_number'].mrz_verified = True
            fields['passport_number'].confidence = 'high'
            verified_any = True

    dob_field, dob_check = line2[13:19], line2[19]
    if dob_check.isdigit() and _mrz_check_digit(dob_field) == int(dob_check):
        mrz_dob = _mrz_date(dob_field)
        if mrz_dob and fields['date_of_birth'].value == mrz_dob.isoformat():
            fields['date_of_birth'].mrz_verified = True
            fields['date_of_birth'].confidence = 'high'
            verified_any = True

    expiry_field, expiry_check = line2[21:27], line2[27]
    if expiry_check.isdigit() and _mrz_check_digit(expiry_field) == int(expiry_check):
        mrz_expiry = _mrz_date(expiry_field)
        if mrz_expiry and fields['passport_expiry_date'].value == mrz_expiry.isoformat():
            fields['passport_expiry_date'].mrz_verified = True
            fields['passport_expiry_date'].confidence = 'high'
            verified_any = True

    return verified_any
