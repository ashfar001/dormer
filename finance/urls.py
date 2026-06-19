from django.urls import path

from . import views

app_name = 'finance'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('payments/add/', views.add_payment, name='add_payment'),
    path('expenses/add/', views.add_expense, name='add_expense'),
    path('closing/add/', views.add_closing, name='add_closing'),
]
