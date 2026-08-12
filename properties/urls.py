from django.urls import path

from . import views

app_name = 'properties'

urlpatterns = [
    path('', views.rooms_beds, name='rooms_beds'),
    path('rooms/add/', views.add_room, name='add_room'),
    path('rooms/<int:pk>/edit/', views.edit_room, name='edit_room'),
    path('rooms/<int:room_pk>/beds/add/', views.add_bed, name='add_bed'),
    path('beds/<int:pk>/status/', views.set_bed_status, name='set_bed_status'),
    path('maintenance/tickets/add/', views.create_maintenance_ticket, name='create_maintenance_ticket'),
    path('maintenance/tickets/<int:pk>/resolve/', views.resolve_maintenance_ticket, name='resolve_maintenance_ticket'),
    path('<int:pk>/edit/', views.edit_property, name='edit_property'),
]
