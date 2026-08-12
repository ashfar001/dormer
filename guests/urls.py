from django.urls import path

from . import views

app_name = 'guests'

urlpatterns = [
    path('qr/<slug:property_code>/', views.qr_start, name='qr_start'),
    path('otp/', views.guest_otp, name='otp'),
    path('otp/resend/', views.resend_otp, name='otp_resend'),
    path('details/', views.guest_details, name='details'),
    path('travel/passport/', views.guest_travel_passport, name='travel_passport'),
    path('travel/passport/scan/', views.guest_passport_scan, name='travel_passport_scan'),
    path('travel/visa/', views.guest_travel_visa, name='travel_visa'),
    path('travel/address/', views.guest_travel_address, name='travel_address'),
    path('id/', views.guest_id_upload, name='id_upload'),
    path('review/', views.guest_review, name='review'),
    path('status/', views.guest_status, name='status'),
]
