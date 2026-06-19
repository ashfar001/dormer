from django.urls import path

from . import reception_views

app_name = 'reception'

urlpatterns = [
    path('', reception_views.dashboard, name='dashboard'),
    path('queue/status/', reception_views.queue_status, name='queue_status'),
    path('qr/', reception_views.desk_qr, name='desk_qr'),
    path('register/', reception_views.guest_register, name='guest_register'),
    path('guests/<int:pk>/', reception_views.guest_profile, name='guest_profile'),
    path('police-verification/', reception_views.police_verification, name='police_verification'),
    path('stays/active/', reception_views.active_stays, name='active_stays'),
    path('stays/<int:pk>/', reception_views.stay_detail, name='stay_detail'),
    path('stays/<int:pk>/checkout/', reception_views.checkout, name='checkout'),
    path('stays/<int:pk>/change-room/', reception_views.change_room_view, name='change_room'),
    path('stays/<int:pk>/notes/add/', reception_views.add_stay_note, name='add_stay_note'),
    path('checkins/<int:pk>/', reception_views.checkin_detail, name='checkin_detail'),
    path('checkins/<int:pk>/capture-live-photo/', reception_views.capture_live_photo, name='capture_live_photo'),
    path('checkins/<int:pk>/approve/', reception_views.approve, name='approve'),
    path('checkins/<int:pk>/reject/', reception_views.reject, name='reject'),
]
