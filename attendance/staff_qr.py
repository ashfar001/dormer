"""The fixed QR code at reception that staff scan to start and end work.

The code never changes by itself, so a photo of it is no proof of anything:
the phone must also be at the property (views.clock_in / clock_out). A manager
can make a new code, which ends the old one.
"""

import base64
import secrets

from django.urls import reverse
from django.utils.crypto import constant_time_compare

from finance.upi import qr_png


def new_code(property_obj):
    property_obj.attendance_qr_token = secrets.token_urlsafe(16)
    property_obj.attendance_qr_required = True
    property_obj.save(update_fields=['attendance_qr_token', 'attendance_qr_required'])


def scan_url(request, property_obj):
    return request.build_absolute_uri(reverse('attendance:scan', args=[property_obj.attendance_qr_token]))


def picture(request, property_obj):
    return 'data:image/png;base64,' + base64.b64encode(qr_png(scan_url(request, property_obj))).decode()


def was_scanned(property_obj, code):
    token = property_obj.attendance_qr_token
    return bool(token and code and constant_time_compare(token, code))


def scan_missing(property_obj, code):
    """True when this property wants a scan and didn't get the right one."""
    return property_obj.attendance_qr_required and not was_scanned(property_obj, code)
