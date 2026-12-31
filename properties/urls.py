from django.urls import path

from . import building_views, calendar_views, map_views, views

app_name = 'properties'

urlpatterns = [
    path('', views.rooms_beds, name='rooms_beds'),
    path('map/', map_views.room_map, name='room_map'),
    path('map/data/', map_views.map_data, name='map_data'),
    path('building/', building_views.building_data, name='building_data'),
    path('map/edit/', map_views.edit_map, name='edit_map'),
    path('map/layout/', map_views.layout_data, name='layout_data'),
    path('map/save/', map_views.save_map, name='save_map'),
    path('map/reset/', map_views.reset_map, name='reset_map'),
    path('map/floors/add/', map_views.add_floor, name='add_floor'),
    path('map/floors/<int:pk>/', map_views.change_floor, name='change_floor'),
    path('stay-calendar/', views.stay_calendar, name='stay_calendar'),
    path('stay-calendar/locks/add/', calendar_views.add_lock, name='add_lock'),
    path('stay-calendar/locks/<int:pk>/move/', calendar_views.change_lock, name='change_lock'),
    path('stay-calendar/locks/<int:pk>/remove/', calendar_views.delete_lock, name='delete_lock'),
    path('rooms/add/', views.add_room, name='add_room'),
    path('rooms/<int:pk>/edit/', views.edit_room, name='edit_room'),
    path('rooms/<int:pk>/delete/', views.delete_room, name='delete_room'),
    path('rooms/<int:room_pk>/beds/add/', views.add_bed, name='add_bed'),
    path('rooms/<int:room_pk>/beds/add-many/', views.add_beds, name='add_beds'),
    path('beds/<int:pk>/edit/', views.edit_bed, name='edit_bed'),
    path('beds/<int:pk>/delete/', views.delete_bed, name='delete_bed'),
    path('beds/<int:pk>/status/', views.set_bed_status, name='set_bed_status'),
    path('beds/bulk-status/', views.bulk_set_bed_status, name='bulk_set_bed_status'),
    path('maintenance/tickets/add/', views.create_maintenance_ticket, name='create_maintenance_ticket'),
    path('maintenance/tickets/<int:pk>/resolve/', views.resolve_maintenance_ticket, name='resolve_maintenance_ticket'),
    path('<int:pk>/edit/', views.edit_property, name='edit_property'),
]
