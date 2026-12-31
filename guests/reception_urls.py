from django.urls import path

from . import reception_views
from .c_form import c_form_pdf

app_name = 'reception'

urlpatterns = [
    path('', reception_views.dashboard, name='dashboard'),
    path('queue/status/', reception_views.queue_status, name='queue_status'),
    path('qr/', reception_views.desk_qr, name='desk_qr'),
    path('checkin/start/', reception_views.start_desk_checkin, name='start_desk_checkin'),
    path('guest-lookup/', reception_views.guest_lookup, name='guest_lookup'),
    path('checkin/details/', reception_views.desk_checkin_details, name='desk_checkin_details'),
    path('checkin/<int:pk>/travel/', reception_views.desk_checkin_travel, name='desk_checkin_travel'),
    path('register/', reception_views.guest_register, name='guest_register'),
    path('guests/<int:pk>/', reception_views.guest_profile, name='guest_profile'),
    path('police-verification/', reception_views.police_verification, name='police_verification'),
    path('stays/active/', reception_views.active_stays, name='active_stays'),
    path('stays/<int:pk>/', reception_views.stay_detail, name='stay_detail'),
    path('stays/<int:pk>/checkout/', reception_views.checkout, name='checkout'),
    path('stays/<int:pk>/invoice/', reception_views.invoice_pdf, name='invoice_pdf'),
    path('stays/<int:pk>/c-form/', c_form_pdf, name='c_form_pdf'),
    path('stays/<int:pk>/change-room/', reception_views.change_room_view, name='change_room'),
    path('stays/<int:pk>/move/', reception_views.move_stay, name='move_stay'),
    path('stays/<int:pk>/payment/', reception_views.take_payment, name='take_payment'),
    path('stays/<int:pk>/extend/', reception_views.extend_stay_view, name='extend_stay'),
    path('stays/<int:pk>/notes/add/', reception_views.add_stay_note, name='add_stay_note'),
    path('checkins/<int:pk>/', reception_views.checkin_detail, name='checkin_detail'),
    path('checkins/<int:pk>/upload-document/', reception_views.upload_document, name='upload_document'),
    path('checkins/<int:pk>/documents/<int:document_pk>/delete/', reception_views.delete_document, name='delete_document'),
    path('checkins/<int:pk>/phone-upload/start/', reception_views.start_phone_upload, name='start_phone_upload'),
    path('checkins/<int:pk>/phone-upload/status/', reception_views.phone_upload_status, name='phone_upload_status'),
    path('checkins/<int:pk>/capture-live-photo/', reception_views.capture_live_photo, name='capture_live_photo'),
    path('checkins/<int:pk>/approve/', reception_views.approve, name='approve'),
    path('checkins/<int:pk>/reject/', reception_views.reject, name='reject'),
]
