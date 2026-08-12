from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

from .models import StaffProfile

GUEST_FILES_ROLES = {StaffProfile.Role.SUPER_ADMIN, StaffProfile.Role.PROPERTY_ADMIN}


def is_guest_files_admin(user):
    if not (user and user.is_authenticated):
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, 'staff_profile', None)
    return bool(profile and profile.role in GUEST_FILES_ROLES)


def guest_files_admin_required(view_func):
    @wraps(view_func)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not is_guest_files_admin(request.user):
            raise PermissionDenied('Guest Files access is restricted to Super Admin and Property Admin roles.')
        return view_func(request, *args, **kwargs)
    return wrapped
