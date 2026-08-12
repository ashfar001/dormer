from django.urls import path

from . import views

app_name = 'core'

urlpatterns = [
    path('health/', views.health, name='health'),
    path('', views.home, name='home'),
    path('dashboard/status/', views.dashboard_status, name='dashboard_status'),
    path('housekeeping/', views.housekeeping_page, name='housekeeping'),
    path('maintenance/', views.maintenance_page, name='maintenance'),
    path('staff/', views.staff_page, name='staff'),
    path('audit-logs/', views.audit_logs, name='audit_logs'),
    path('settings/', views.settings_page, name='settings'),
    path('settings/roles/', views.settings_roles, name='settings_roles'),
    path('settings/security/', views.settings_security, name='settings_security'),
    path('settings/retention/', views.settings_retention, name='settings_retention'),
    path('settings/storage/', views.settings_storage, name='settings_storage'),
    path('settings/system/', views.settings_system, name='settings_system'),
    path('no-property/', views.no_property, name='no_property'),
    path('switch-property/', views.switch_property, name='switch_property'),
    path('terms/', views.terms, name='terms'),
    path('privacy/', views.privacy, name='privacy'),
]
