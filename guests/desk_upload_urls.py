from django.urls import path

from . import views

app_name = 'desk_upload'

urlpatterns = [
    path('<uuid:token>/', views.desk_upload_capture, name='capture'),
]
