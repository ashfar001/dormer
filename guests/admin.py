from django.contrib import admin

from .models import Guest, GuestCheckinSession, GuestDocument, GuestFlag, GuestLivePhoto, GuestStay, GuestStayNote, RoomChange


class GuestFlagInline(admin.TabularInline):
    model = GuestFlag
    extra = 0


@admin.register(Guest)
class GuestAdmin(admin.ModelAdmin):
    list_display = ('name', 'mobile_number', 'nationality', 'id_type', 'id_number', 'updated_at')
    search_fields = ('name', 'mobile_number', 'id_number', 'nationality')
    inlines = [GuestFlagInline]


@admin.register(GuestCheckinSession)
class GuestCheckinSessionAdmin(admin.ModelAdmin):
    list_display = ('mobile_number', 'property', 'booking_type', 'verification_status', 'status', 'otp_verified', 'expires_at', 'updated_at')
    list_filter = ('status', 'booking_type', 'property', 'otp_verified')
    search_fields = ('mobile_number', 'session_id')


@admin.register(GuestStay)
class GuestStayAdmin(admin.ModelAdmin):
    list_display = ('guest', 'property', 'bed', 'status', 'payment_status', 'check_in_date', 'checkout_date', 'approved_at', 'checked_out_at')
    list_filter = ('status', 'payment_status', 'property', 'check_in_date')
    search_fields = ('guest__name', 'guest__mobile_number', 'bed__label', 'bed__room__name')


@admin.register(GuestDocument)
class GuestDocumentAdmin(admin.ModelAdmin):
    list_display = ('guest', 'property', 'original_filename', 'compressed', 'created_at')
    list_filter = ('property', 'compressed', 'created_at')
    search_fields = ('guest__name', 'guest__mobile_number', 'original_filename')


@admin.register(GuestLivePhoto)
class GuestLivePhotoAdmin(admin.ModelAdmin):
    list_display = ('guest', 'property', 'captured_by', 'captured_at', 'compressed')
    list_filter = ('property', 'compressed', 'captured_at')


@admin.register(GuestFlag)
class GuestFlagAdmin(admin.ModelAdmin):
    list_display = ('guest', 'flag_type', 'is_active', 'created_by', 'created_at')
    list_filter = ('flag_type', 'is_active')
    search_fields = ('guest__name', 'guest__mobile_number', 'notes')


@admin.register(GuestStayNote)
class GuestStayNoteAdmin(admin.ModelAdmin):
    list_display = ('stay', 'note_type', 'created_by', 'created_at')
    list_filter = ('note_type', 'created_at')
    search_fields = ('stay__guest__name', 'body')


@admin.register(RoomChange)
class RoomChangeAdmin(admin.ModelAdmin):
    list_display = ('stay', 'from_bed', 'to_bed', 'changed_by', 'changed_at')
    list_filter = ('changed_at',)
    search_fields = ('stay__guest__name', 'reason')
