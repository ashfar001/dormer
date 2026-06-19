from django.urls import path

from . import views

app_name = 'properties'

urlpatterns = [
    path('', views.rooms_beds, name='rooms_beds'),
]
