from django.urls import path

from . import views

app_name = 'reports'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('revenue/', views.revenue_report, name='revenue'),
    path('revenue/export/', views.revenue_export, name='revenue_export'),
    path('revenue/export/pdf/', views.revenue_export_pdf, name='revenue_export_pdf'),
    path('inventory/', views.inventory_report, name='inventory'),
    path('inventory/export/pdf/', views.inventory_export_pdf, name='inventory_export_pdf'),
    path('inventory/export/excel/', views.inventory_export_excel, name='inventory_export_excel'),
    path('guests/', views.guests_report, name='guests'),
    path('guests/export/', views.guests_export, name='guests_export'),
    path('guests/export/pdf/', views.guests_export_pdf, name='guests_export_pdf'),
    path('operations/', views.operations_report, name='operations'),
    path('operations/export/', views.operations_export, name='operations_export'),
    path('operations/export/pdf/', views.operations_export_pdf, name='operations_export_pdf'),
]
