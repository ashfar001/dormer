from django.contrib import admin

from .models import Bed, Floor, Property, Room


class BedInline(admin.TabularInline):
    model = Bed
    extra = 2


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'created_at')
    search_fields = ('name', 'code')


@admin.register(Floor)
class FloorAdmin(admin.ModelAdmin):
    list_display = ('name', 'property', 'sort_order')
    list_filter = ('property',)


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ('name', 'property', 'floor', 'dorm_gender', 'is_active')
    list_filter = ('property', 'dorm_gender', 'is_active')
    inlines = [BedInline]


@admin.register(Bed)
class BedAdmin(admin.ModelAdmin):
    list_display = ('label', 'room', 'status', 'reserved_by_session', 'locked_until')
    list_filter = ('status', 'room__property')
    search_fields = ('label', 'room__name')
