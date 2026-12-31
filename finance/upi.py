"""The UPI payment link behind the QR code a guest scans to pay."""

from decimal import Decimal, InvalidOperation
from io import BytesIO
from urllib.parse import quote, urlencode

import qrcode

MAX_AMOUNT = Decimal('99999999.99')


def read_amount(value):
    """The amount typed in a form, or None if a QR can't ask for it."""
    try:
        amount = Decimal(str(value).strip()).quantize(Decimal('0.01'))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and 0 < amount <= MAX_AMOUNT else None


def payment_link(upi_id, payee, amount, note=''):
    fields = {'pa': upi_id, 'pn': payee, 'am': f'{amount:.2f}', 'cu': 'INR'}
    if note:
        fields['tn'] = note[:50]
    return 'upi://pay?' + urlencode(fields, quote_via=quote, safe='@')


def qr_png(text):
    buffer = BytesIO()
    qrcode.make(text, box_size=8, border=3).save(buffer, format='PNG')
    return buffer.getvalue()
