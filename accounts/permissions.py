"""Role-based access control and tenant scoping for staff views.

Every staff-facing view must use ``role_required`` instead of a bare
``login_required``. The decorator:

- rejects users whose ``StaffProfile.role`` is not in the allowed set (403),
- redirects staff who have no assigned property to an explanation page
  instead of silently showing them every property's data,
- resolves the request's active property once and stores it on
  ``request.active_property``.

Property admins and super admins are always allowed; pass additional roles
to open a view up to other staff. ``@role_required()`` therefore means
"admins only".
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from properties.models import Property

from .models import StaffProfile

Role = StaffProfile.Role

# Roles that operate across all properties when no active property is chosen.
GLOBAL_ROLES = {Role.SUPER_ADMIN}
# Roles implicitly allowed on every staff view.
ADMIN_ROLES = {Role.SUPER_ADMIN, Role.PROPERTY_ADMIN}

ACTIVE_PROPERTY_SESSION_KEY = 'active_property_id'

# Sidebar section -> roles allowed to open it, kept in sync with each
# view's @role_required(...) roles so staff are never shown a link that
# 403s. Admins (ADMIN_ROLES) see every section regardless of this map.
NAV_ACCESS = {
    'dashboard': (Role.RECEPTIONIST, Role.STAFF),
    'reception': (Role.RECEPTIONIST,),
    'guests': (Role.RECEPTIONIST,),
    'bookings': (Role.RECEPTIONIST,),
    'desk_qr': (Role.RECEPTIONIST,),
    'pos': (Role.RECEPTIONIST,),  # matches inventory.views.POS_ROLES
    'rooms_beds': (Role.RECEPTIONIST,),
    'housekeeping': (Role.RECEPTIONIST,),
    'maintenance': (Role.RECEPTIONIST, Role.STAFF),
    'inventory': (),  # admin-only (ADMIN_ROLES always allowed; no staff role assigned)
    'accounts': (Role.ACCOUNTANT,),
    'reports': (Role.ACCOUNTANT,),
    'team_attendance': (Role.MANAGER,),
}


def staff_profile_for(user):
    return getattr(user, 'staff_profile', None)


def is_admin_role(user):
    """True for staff whose role is always allowed (role_required's implicit ADMIN_ROLES)."""
    if user.is_superuser:
        return True
    profile = staff_profile_for(user)
    return profile is not None and profile.role in ADMIN_ROLES


def visible_nav_slugs(user):
    """Sidebar sections this user's role may open — see NAV_ACCESS."""
    if is_admin_role(user):
        return set(NAV_ACCESS)
    profile = staff_profile_for(user)
    if profile is None:
        return set()
    return {slug for slug, roles in NAV_ACCESS.items() if profile.role in roles}


def is_global_admin(user):
    """True for users who may operate across every property."""
    if user.is_superuser:
        return True
    profile = staff_profile_for(user)
    return profile is not None and profile.role in GLOBAL_ROLES


def get_active_property(request):
    """Resolve the single property this request operates on.

    Global admins choose a property via the topbar switcher (stored in the
    session); ``None`` means "all properties". Other staff always operate on
    their assigned property — never a fallback.
    """
    if is_global_admin(request.user):
        property_id = request.session.get(ACTIVE_PROPERTY_SESSION_KEY)
        if property_id:
            return Property.objects.filter(pk=property_id).first()
        return None
    profile = staff_profile_for(request.user)
    return profile.property if profile else None


def scope_queryset(request, queryset, field='property'):
    """Filter a queryset down to the request's active property.

    Global admins with no active property selected see everything; everyone
    else is filtered unconditionally (role_required guarantees they have a
    property).
    """
    active = getattr(request, 'active_property', None)
    if active is None and is_global_admin(request.user):
        return queryset
    # A plain pk/id lookup (used when the model itself IS Property) needs
    # the raw pk value — unlike a ForeignKey lookup, Django won't coerce a
    # model instance for the model's own AutoField.
    value = active.pk if field in ('pk', 'id') else active
    return queryset.filter(**{field: value})


def role_required(*roles, require_property=False):
    """Restrict a view to admins plus the given roles, with tenancy set up.

    ``require_property=True`` guarantees ``request.active_property`` is a
    concrete Property (needed by create views); global admins who haven't
    picked one are sent back with a message unless only one property exists.
    """
    allowed = set(roles) | ADMIN_ROLES

    def decorator(view_func):
        @wraps(view_func)
        @login_required
        def wrapper(request, *args, **kwargs):
            user = request.user
            profile = staff_profile_for(user)
            if not user.is_superuser:
                if profile is None or profile.role not in allowed:
                    from audit.utils import log_action

                    log_action(request, 'auth.denied', metadata={'view': view_func.__name__})
                    return render(request, '403.html', status=403)
                if profile.role not in GLOBAL_ROLES and profile.property_id is None:
                    return redirect('core:no_property')

            request.active_property = get_active_property(request)

            if require_property and request.active_property is None:
                # Only global admins can reach this state.
                only_property = Property.objects.order_by('name').first()
                if only_property is not None and Property.objects.count() == 1:
                    request.active_property = only_property
                else:
                    messages.warning(request, 'Select an active property first to use this page.')
                    return redirect('core:home')

            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator
