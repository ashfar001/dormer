"""
Extra gate stacked on top of accounts.permissions.role_required: reception
staff also need the Django-native `loyalty.can_redeem_discount` permission
(see CouponRedemption.Meta.permissions) before reaching any redemption
view.

This is the first use of Django's built-in permission system anywhere in
this codebase — everywhere else, access is role-based via
role_required/NAV_ACCESS (see accounts/permissions.py), and there is no
existing precedent for per-user Permission grants. It's introduced here
specifically because this feature calls for a permission an admin can hand
to individual staff (or a group) beyond "any receptionist" — role_required
alone can't express that. Grant it from /admin/ → Users → a staff member →
"User permissions" (or via a Group for many staff at once).
"""

from functools import wraps

from django.shortcuts import render

from accounts.permissions import Role, role_required
from audit.utils import log_action

# Base role gate — admins are always allowed on top of this (role_required's
# implicit ADMIN_ROLES), same as every other reception-adjacent view.
LOYALTY_ROLES = (Role.RECEPTIONIST,)


def loyalty_permission_required(view_func):
    @wraps(view_func)
    def _permission_checked(request, *args, **kwargs):
        if not request.user.has_perm('loyalty.can_redeem_discount'):
            log_action(request, 'auth.denied', metadata={
                'view': view_func.__name__,
                'reason': 'missing loyalty.can_redeem_discount',
            })
            return render(request, '403.html', status=403)
        return view_func(request, *args, **kwargs)

    # role_required is the outer decorator (login + role + active_property
    # setup happens first), matching the @role_required(...) / @require_POST
    # ordering used throughout inventory/views.py and reception_views.py.
    return role_required(*LOYALTY_ROLES, require_property=True)(_permission_checked)
