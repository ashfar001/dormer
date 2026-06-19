from django.urls import path

from . import views

app_name = 'integrations'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('channels/add/', views.add_channel, name='add_channel'),
    path('rates/add/', views.add_rate_rule, name='add_rate_rule'),
    path('templates/add/', views.add_template, name='add_template'),
    path('notifications/log/', views.log_notification, name='log_notification'),
]
