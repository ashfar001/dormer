from django.urls import path

from . import views

app_name = 'finance'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('payments/', views.payment_list, name='payment_list'),
    path('payments/export/', views.payment_export, name='payment_export'),
    path('upi-qr/<int:pk>/', views.upi_qr, name='upi_qr'),
    path('payments/add/', views.add_payment, name='add_payment'),
    path('payments/<int:pk>/', views.payment_detail, name='payment_detail'),
    path('payments/<int:pk>/void/', views.payment_void, name='payment_void'),
    path('expenses/', views.expense_list, name='expense_list'),
    path('expenses/export/', views.expense_export, name='expense_export'),
    path('expenses/add/', views.add_expense, name='add_expense'),
    path('closing/', views.closing_list, name='closing_list'),
    path('closing/add/', views.add_closing, name='add_closing'),
]
