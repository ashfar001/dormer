from django.urls import path

from . import views

app_name = 'core'

urlpatterns = [
    path('', views.home, name='home'),
    path('dashboard/status/', views.dashboard_status, name='dashboard_status'),
    path('housekeeping/', views.housekeeping_page, name='housekeeping'),
    path('maintenance/', views.maintenance_page, name='maintenance'),
    path('staff/', views.staff_page, name='staff'),
    path('audit-logs/', views.audit_logs, name='audit_logs'),
    path('settings/', views.settings_page, name='settings'),
]
