from django.urls import path

from . import admin_views, views

app_name = 'loyalty'

urlpatterns = [
    # Reception-facing redemption flow
    path('redeem/<int:guest_id>/', views.redeem, name='redeem'),
    path('check/', views.check_eligibility, name='check-eligibility'),
    path('redeem/<int:guest_id>/send-otp/', views.send_otp, name='send-otp'),
    path('redeem/<int:redemption_id>/verify/', views.verify_redeem, name='verify-redeem'),

    # Super Admin configuration UI (Settings → Loyalty & Discounts)
    path('admin/', admin_views.admin_dashboard, name='admin-dashboard'),
    path('admin/tiers/', admin_views.admin_tiers, name='admin-tiers'),
    path('admin/tiers/add/', admin_views.admin_tier_form, name='admin-tier-add'),
    path('admin/tiers/<int:pk>/edit/', admin_views.admin_tier_form, name='admin-tier-edit'),
    path('admin/tiers/<int:pk>/toggle/', admin_views.admin_tier_toggle_active, name='admin-tier-toggle'),
    path('admin/tiers/<int:pk>/delete/', admin_views.admin_tier_delete, name='admin-tier-delete'),
    path('admin/sources/', admin_views.admin_sources, name='admin-sources'),
    path('admin/sources/<int:pk>/toggle/', admin_views.admin_source_toggle, name='admin-source-toggle'),
    path('admin/redemptions/', admin_views.admin_redemptions, name='admin-redemptions'),
    path('admin/redemptions/<int:pk>/void/', admin_views.admin_redemption_void, name='admin-redemption-void'),
]
