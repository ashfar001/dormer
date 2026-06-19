from django.urls import path

from . import secure_views

app_name = 'secure'

urlpatterns = [
    path('documents/<int:pk>/', secure_views.document, name='document'),
    path('live-photos/<int:pk>/', secure_views.live_photo, name='live_photo'),
]
