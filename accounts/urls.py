from django.urls import path

from . import views

app_name = 'accounts'

urlpatterns = [
    path('profile/', views.my_profile, name='my_profile'),
    path('add/', views.add_staff, name='add_staff'),
    path('<int:pk>/edit/', views.edit_staff, name='edit_staff'),
    path('<int:pk>/deactivate/', views.deactivate_staff, name='deactivate_staff'),
    path('<int:pk>/reactivate/', views.reactivate_staff, name='reactivate_staff'),
    path('presets/', views.staff_presets, name='staff_presets'),
    path('presets/add/', views.add_staff_preset, name='add_staff_preset'),
    path('presets/<int:pk>/edit/', views.edit_staff_preset, name='edit_staff_preset'),
    path('presets/<int:pk>/deactivate/', views.deactivate_staff_preset, name='deactivate_staff_preset'),
]
