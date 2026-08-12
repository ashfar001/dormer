from django.urls import path

from . import vault_views

app_name = 'vault'

urlpatterns = [
    path('verify/', vault_views.vault_reauth, name='vault_reauth'),
    path('', vault_views.vault_library, name='vault_library'),
    path('documents/<int:pk>/', vault_views.vault_document, name='vault_document'),
    path('live-photos/<int:pk>/', vault_views.vault_live_photo, name='vault_live_photo'),
    path('download-zip/', vault_views.vault_zip_download, name='vault_zip'),
]
