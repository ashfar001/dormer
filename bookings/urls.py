from django.urls import path

from . import views

app_name = 'bookings'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('add/', views.add_booking, name='add_booking'),
    path('quick/', views.quick_booking, name='quick_booking'),
    path('<int:pk>/move/', views.move, name='move'),
    path('<int:pk>/beds/', views.assign_booking_beds, name='assign_beds'),
    path('<int:pk>/cancel/', views.cancel, name='cancel'),
    path('<int:pk>/no-show/', views.mark_no_show, name='mark_no_show'),
    path('<int:pk>/start-checkin/', views.start_checkin, name='start_checkin'),
]
