from django.urls import path

from . import views

app_name = 'attendance'

urlpatterns = [
    path('me/', views.my_attendance, name='my_attendance'),
    path('me/payroll/', views.payroll, name='payroll'),
    path('me/<int:property_pk>/clock-in/', views.clock_in, name='clock_in'),
    path('me/<int:property_pk>/clock-out/', views.clock_out, name='clock_out'),
    path('me/<int:property_pk>/ping/', views.ping, name='ping'),
    path('me/records/<int:pk>/left-at/', views.report_left, name='report_left'),
    path('scan/<str:code>/', views.scan, name='scan'),
    path('staff-qr/', views.staff_qr, name='staff_qr'),
    path('now/', views.who_is_here, name='who_is_here'),
    path('now/ask/', views.ask_now, name='ask_now'),
    path('me/push-subscribe/', views.save_push_subscription, name='save_push_subscription'),
    path('assignments/', views.assignments, name='assignments'),
    path('assignments/add/', views.add_assignment, name='add_assignment'),
    path('assignments/<int:pk>/edit/', views.edit_assignment, name='edit_assignment'),
    path('assignments/<int:pk>/deactivate/', views.deactivate_assignment, name='deactivate_assignment'),
    path('assignments/staff/<int:staff_pk>/test-push/', views.test_push_notification, name='test_push_notification'),
    path('review/', views.review, name='review'),
    path('review/<int:pk>/confirm/', views.confirm_review, name='confirm_review'),
    path('records/', views.records, name='records'),
    path('records/export/', views.records_export, name='records_export'),
    path('records/<int:pk>/edit/', views.edit_record, name='edit_record'),
    path('records/<int:pk>/delete/', views.delete_record, name='delete_record'),
    path('leave/request/', views.request_leave, name='request_leave'),
    path('leave/', views.leave_requests, name='leave_requests'),
    path('leave/export/', views.leave_requests_export, name='leave_requests_export'),
    path('leave/<int:pk>/<str:decision>/', views.leave_decide, name='leave_decide'),
    path('payouts/', views.payouts, name='payouts'),
    path('payouts/add/', views.add_payout, name='add_payout'),
    path('payouts/<int:pk>/delete/', views.delete_payout, name='delete_payout'),
    path('payouts/export/', views.payouts_export, name='payouts_export'),
]
