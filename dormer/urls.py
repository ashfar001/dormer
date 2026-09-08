"""
URL configuration for dormer project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import views as auth_views
from django.urls import include, path

urlpatterns = [
    path('', include('core.urls')),
    path('qr/<slug:property_code>/', include('guests.qr_urls')),
    path('guest/', include('guests.urls')),
    path('reception/', include('guests.reception_urls')),
    path('desk-upload/', include('guests.desk_upload_urls')),
    path('staff/manage/', include('accounts.urls')),
    path('rooms-beds/', include('properties.urls')),
    path('bookings/', include('bookings.urls')),
    path('inventory/', include('inventory.urls')),
    path('finance/', include('finance.urls')),
    path('loyalty/', include('loyalty.urls')),
    path('integrations/', include('integrations.urls')),
    path('reports/', include('reports.urls')),
    path('attendance/', include('attendance.urls')),
    path('secure/', include('guests.secure_urls')),
    path('settings/guest-files/', include('guests.vault_urls')),
    path('accounts/login/', auth_views.LoginView.as_view(template_name='core/login.html'), name='login'),
    path('accounts/logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('admin/', admin.site.urls),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
