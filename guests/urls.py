from django.urls import path

from . import views

app_name = 'guests'

urlpatterns = [
    path('qr/<slug:property_code>/', views.qr_start, name='qr_start'),
    path('otp/', views.guest_otp, name='otp'),
    path('details/', views.guest_details, name='details'),
    path('id/', views.guest_id_upload, name='id_upload'),
    path('status/', views.guest_status, name='status'),
]
