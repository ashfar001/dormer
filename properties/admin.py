from django.contrib import admin
from django.db.models import Count

from accounts.models import StaffProfile

from .models import Bed, Floor, MaintenanceTicket, Property, Room, RoomType


class StaffProfileInline(admin.TabularInline):
    """Staff-to-property assignment — reuses the existing StaffProfile
    model (accounts app) rather than a separate access-control system.
    """
    model = StaffProfile
    extra = 0
    fields = ('user', 'role', 'attendance_enabled', 'last_seen_at')
    readonly_fields = ('last_seen_at',)
    autocomplete_fields = ['user']
    show_change_link = True
    verbose_name = 'Staff member'
    verbose_name_plural = 'Staff assigned to this property'


class FloorInline(admin.TabularInline):
    model = Floor
    extra = 0
    fields = ('name', 'sort_order')
    show_change_link = True


class RoomInline(admin.TabularInline):
    """Read-mostly view of the rooms belonging to this property — bed
    management itself stays on RoomAdmin's own BedInline (Django admin
    doesn't support nesting a second level of inline), reached via
    "Change" from here.
    """
    model = Room
    extra = 0
    fields = ('name', 'room_type', 'floor', 'dorm_gender', 'is_active', 'bed_count')
    readonly_fields = ('bed_count',)
    show_change_link = True

    def bed_count(self, obj):
        return obj.beds.count() if obj.pk else '—'
    bed_count.short_description = 'Beds'

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = (
        'name', 'code', 'is_active', 'phone', 'email',
        'staff_count', 'room_count', 'bed_count', 'created_at',
    )
    list_display_links = ('name', 'code')
    list_filter = ('is_active',)
    list_editable = ('is_active',)
    search_fields = ('name', 'code', 'phone', 'email', 'address')
    ordering = ('name',)
    date_hierarchy = 'created_at'
    readonly_fields = ('created_at', 'stock_action_password_status')
    inlines = [StaffProfileInline, FloorInline, RoomInline]
    actions = ['activate_properties', 'deactivate_properties']

    fieldsets = (
        (None, {'fields': ('name', 'code', 'is_active')}),
        ('Contact', {'fields': ('address', 'phone', 'email')}),
        ('Attendance geofencing', {
            'fields': ('latitude', 'longitude', 'checkin_radius_meters'),
            'description': 'Used to confirm staff are on-site when they clock in/out.',
        }),
        ('Security', {
            'fields': ('stock_action_password_status',),
            'description': (
                'The inventory stock-action password is set from Settings → System '
                'inside the app (Property Admin/Super Admin), not here — that keeps '
                'the plaintext value out of Django admin request logs/history.'
            ),
        }),
        ('Metadata', {'fields': ('created_at',)}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _staff_count=Count('staffprofile', distinct=True),
            _room_count=Count('rooms', distinct=True),
            _bed_count=Count('rooms__beds', distinct=True),
        )

    @admin.display(description='Staff', ordering='_staff_count')
    def staff_count(self, obj):
        return obj._staff_count

    @admin.display(description='Rooms', ordering='_room_count')
    def room_count(self, obj):
        return obj._room_count

    @admin.display(description='Beds', ordering='_bed_count')
    def bed_count(self, obj):
        return obj._bed_count

    @admin.display(description='Stock action password')
    def stock_action_password_status(self, obj):
        return 'Configured' if obj.has_stock_action_password else 'Not set'

    @admin.action(description='Activate selected properties')
    def activate_properties(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} propert{"y" if updated == 1 else "ies"} activated.')

    @admin.action(description='Deactivate selected properties')
    def deactivate_properties(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} propert{"y" if updated == 1 else "ies"} deactivated.')


@admin.register(Floor)
class FloorAdmin(admin.ModelAdmin):
    list_display = ('name', 'property', 'sort_order')
    list_filter = ('property',)
    search_fields = ('name', 'property__name')
    ordering = ('property__name', 'sort_order', 'name')


@admin.register(RoomType)
class RoomTypeAdmin(admin.ModelAdmin):
    list_display = ('name', 'property')
    list_filter = ('property',)
    search_fields = ('name', 'property__name')
    ordering = ('property__name', 'name')


class BedInline(admin.TabularInline):
    model = Bed
    extra = 2
    fields = ('label', 'status', 'locked_until')


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ('name', 'property', 'room_type', 'floor', 'dorm_gender', 'is_active', 'bed_count')
    list_filter = ('property', 'room_type', 'dorm_gender', 'is_active')
    search_fields = ('name', 'property__name', 'floor__name')
    ordering = ('property__name', 'name')
    inlines = [BedInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_bed_count=Count('beds', distinct=True))

    @admin.display(description='Beds', ordering='_bed_count')
    def bed_count(self, obj):
        return obj._bed_count


@admin.register(Bed)
class BedAdmin(admin.ModelAdmin):
    list_display = ('label', 'room', 'room_property', 'status', 'reserved_by_session', 'locked_until')
    list_filter = ('status', 'room__property')
    search_fields = ('label', 'room__name', 'room__property__name')
    ordering = ('room__property__name', 'room__name', 'label')
    autocomplete_fields = ['room']

    @admin.display(description='Property', ordering='room__property__name')
    def room_property(self, obj):
        return obj.room.property


@admin.register(MaintenanceTicket)
class MaintenanceTicketAdmin(admin.ModelAdmin):
    list_display = ('bed', 'priority', 'status', 'created_by', 'created_at', 'resolved_by', 'resolved_at')
    list_filter = ('status', 'priority', 'bed__room__property')
    search_fields = ('description', 'bed__label', 'bed__room__name')
    ordering = ('-created_at',)
