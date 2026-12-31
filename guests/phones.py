"""Phone numbers arrive as "98765 43210", "09876543210" or "+91 98765 43210".

They are kept as typed, so anything that looks a person up by number goes
through here instead of comparing the text.
"""

from django.db.models import Q

HOME_CODE = '91'


def full_digits(number):
    """The number with its country code and nothing else ('919876543210'),
    or '' when it can't be a full phone number."""
    text = (number or '').strip()
    digits = ''.join(char for char in text if char in '0123456789')
    if not text.startswith('+'):
        if digits.startswith('00'):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith('0'):
            digits = digits[1:]
        if len(digits) == 10:
            digits = HOME_CODE + digits
    return digits if 10 <= len(digits) <= 15 else ''


def same_number(number, field='mobile_number'):
    """A filter for records holding this number, however it was typed."""
    text = (number or '').strip()
    full = full_digits(text)
    if not full:
        return Q(**{field: text}) if text else Q(pk__in=[])
    ways = {text, full, '+' + full, '00' + full}
    if full.startswith(HOME_CODE) and len(full) == 12:
        local = full[2:]
        ways |= {local, '0' + local}
        for prefix in ('', '+91 ', '91 ', '+91-'):
            ways |= {f'{prefix}{local}', f'{prefix}{local[:5]} {local[5:]}'}
    return Q(**{f'{field}__in': sorted(ways)})
