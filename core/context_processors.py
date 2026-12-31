from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import SimpleLazyObject

from guests.models import GuestCheckinSession

# (url_name, slug, label, lucide icon) for every page in the Settings tab
# bar. Add a new admin page here and it appears in the tab bar automatically
# — no template edits needed.
SETTINGS_SECTIONS = [
    ('core:settings', 'properties', 'Properties', 'building-2'),
    ('accounts:staff_presets', 'presets', 'Presets', 'layout-template'),
    ('attendance:assignments', 'attendance', 'Attendance', 'map-pin-check'),
    ('core:settings_roles', 'roles', 'Roles', 'shield-check'),
    ('loyalty:admin-dashboard', 'loyalty', 'Loyalty & Discounts', 'gift'),
    ('core:settings_security', 'security', 'Security', 'lock-keyhole'),
    ('core:settings_retention', 'retention', 'Retention Policies', 'archive'),
    ('core:settings_storage', 'storage', 'Storage', 'hard-drive'),
    ('vault:vault_library', 'guest_files', 'Guest Files', 'folder-lock'),
    ('core:settings_system', 'system', 'System Settings', 'settings-2'),
]

# Priority-ordered candidates for the mobile bottom-nav bar — filtered down
# to whatever the user's role can actually open (see NAV_ACCESS), then
# capped at 4 slots with Attendance always taking the 5th.
BOTTOM_NAV_PRIORITY = [
    ('dashboard', 'core:home', 'layout-dashboard', 'Home'),
    ('reception', 'reception:dashboard', 'clipboard-check', 'Verify'),
    ('guests', 'reception:guest_register', 'users-round', 'Guests'),
    ('rooms_beds', 'properties:rooms_beds', 'bed-double', 'Beds'),
    ('inventory', 'inventory:dashboard', 'package-open', 'Stock'),
    ('accounts', 'finance:dashboard', 'wallet-cards', 'Money'),
    ('reports', 'reports:dashboard', 'chart-column', 'Reports'),
    ('team_attendance', 'attendance:records', 'users-round', 'Team'),
]


# The centre slot of the staff tab bar — the single action that role reaches
# for most. Keyed by StaffProfile.role; every target is already permitted for
# that role, so the tab never lands on a 403.
STAFF_TAB_PRIMARY = {
    'accountant': ('finance:add_payment', 'wallet-cards', 'Collect'),
    'manager': ('attendance:records', 'users-round', 'Team'),
    'staff': ('core:maintenance', 'wrench', 'Report'),
}


def _staff_tabs(user, profile):
    """Five-slot mobile tab bar: Home, Attendance, a raised role-primary
    action, Payout, Profile. Rendered only for the roles that get the
    mobile staff shell."""
    primary = STAFF_TAB_PRIMARY.get(profile.role)
    if profile.role == 'receptionist':
        # Guests all day long; attendance is the first card on Home, and
        # payout is in the Profile sheet.
        return {
            'primary': {'url_name': 'reception:start_desk_checkin', 'icon': 'user-round-plus', 'label': 'Check in'},
            'left': [
                {'url_name': 'core:home', 'icon': 'house', 'label': 'Home', 'match': 'core:home'},
                {'url_name': 'reception:active_stays', 'icon': 'users-round', 'label': 'Guests', 'match': 'reception:active_stays'},
            ],
            'right': [
                {'url_name': 'inventory:guest_purchase', 'icon': 'shopping-cart', 'label': 'Sell', 'match': 'inventory:guest_purchase'},
            ],
        }
    return {
        'primary': (
            {'url_name': primary[0], 'icon': primary[1], 'label': primary[2]}
            if primary else None
        ),
        'left': [
            {'url_name': 'core:home', 'icon': 'house', 'label': 'Home', 'match': 'core:home'},
            {'url_name': 'attendance:my_attendance', 'icon': 'clock', 'label': 'Attendance',
             'match': 'attendance:my_attendance'},
        ],
        'right': [
            {'url_name': 'attendance:payroll', 'icon': 'wallet', 'label': 'Payout', 'match': 'attendance:payroll'},
        ],
    }


def _shifts_to_review(user, property_obj):
    from accounts.permissions import is_global_admin
    from attendance.models import AttendanceRecord

    records = AttendanceRecord.objects.filter(needs_review=True)
    if property_obj is not None or not is_global_admin(user):
        records = records.filter(property=property_obj)
    return records.count()


def _open_shift_ping_urls(user):
    """Where this person's phone reports its location while a shift is open."""
    from attendance.models import AttendanceRecord

    property_ids = AttendanceRecord.objects.open_shifts().filter(staff__user=user).values_list('property_id', flat=True)
    return ' '.join(reverse('attendance:ping', args=[pk]) for pk in sorted(set(property_ids)))


def shell_context(request):
    property_obj = None
    pending_reception_count = 0
    can_switch_property = False
    switchable_properties = []
    visible_nav = set()
    user_is_admin_role = False
    pos_open_bill_count = 0
    shifts_to_review_count = 0
    open_shift_ping_urls = ''
    user = getattr(request, 'user', None)
    if user and user.is_authenticated:
        from accounts.permissions import get_active_property, is_admin_role, is_global_admin, visible_nav_slugs
        from properties.models import Property

        property_obj = get_active_property(request)
        can_switch_property = is_global_admin(user)
        if can_switch_property:
            switchable_properties = Property.objects.filter(is_active=True).order_by('name')
        sessions = GuestCheckinSession.objects.pending().filter(status=GuestCheckinSession.Status.PENDING_RECEPTION)
        if property_obj is not None or not can_switch_property:
            sessions = sessions.filter(property=property_obj)
        pending_reception_count = sessions.count()
        visible_nav = visible_nav_slugs(user)
        # Lazy: only pages that show the count (attendance tabs) or build a
        # full page (the ping config) pay for these queries.
        shifts_to_review_count = SimpleLazyObject(lambda: _shifts_to_review(user, property_obj))
        open_shift_ping_urls = SimpleLazyObject(lambda: _open_shift_ping_urls(user))
        user_is_admin_role = is_admin_role(user)
        if 'pos' in visible_nav:
            from inventory.models import GuestPurchase

            open_bills = GuestPurchase.objects.filter(payment_status=GuestPurchase.PaymentStatus.PENDING)
            if property_obj is not None or not can_switch_property:
                open_bills = open_bills.filter(property=property_obj)
            pos_open_bill_count = open_bills.values('guest_id').distinct().count()
    bottom_nav = [
        {'url_name': url_name, 'icon': icon, 'label': label}
        for slug, url_name, icon, label in BOTTOM_NAV_PRIORITY
        if slug in visible_nav or (slug == 'dashboard' and user_is_admin_role)
    ][:4]
    fab_url_name = 'reception:dashboard' if 'reception' in visible_nav else 'attendance:my_attendance'
    fab_icon = 'scan-line' if 'reception' in visible_nav else 'map-pin-check'

    # Non-admin staff get the mobile-first shell (own tab bar + account
    # sheet); admins keep the wide operational shell.
    staff_shell = False
    staff_tabs = None
    if user and user.is_authenticated and not user_is_admin_role:
        from core.views import STAFF_DASHBOARD_ROLES

        profile = getattr(user, 'staff_profile', None)
        if profile is not None and profile.role in STAFF_DASHBOARD_ROLES:
            staff_shell = True
            staff_tabs = _staff_tabs(user, profile)

    return {
        'current_property': property_obj,
        'current_date': timezone.localdate(),
        'pending_reception_count': pending_reception_count,
        'pos_open_bill_count': pos_open_bill_count,
        'shifts_to_review_count': shifts_to_review_count,
        'open_shift_ping_urls': open_shift_ping_urls,
        'can_switch_property': can_switch_property,
        'switchable_properties': switchable_properties,
        'settings_sections': SETTINGS_SECTIONS,
        'visible_nav': visible_nav,
        'user_is_admin_role': user_is_admin_role,
        'bottom_nav': bottom_nav,
        'fab_url_name': fab_url_name,
        'fab_icon': fab_icon,
        'staff_shell': staff_shell,
        'staff_tabs': staff_tabs,
        'vapid_public_key': settings.VAPID_PUBLIC_KEY,
    }
