from datetime import timedelta

from django.utils import timezone

ACTIVITY_WRITE_INTERVAL = timedelta(minutes=5)


class StaffActivityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, 'user', None)
        if user and user.is_authenticated and hasattr(user, 'staff_profile'):
            profile = user.staff_profile
            now = timezone.now()
            if profile.last_seen_at is None or now - profile.last_seen_at >= ACTIVITY_WRITE_INTERVAL:
                profile.last_seen_at = now
                profile.last_action = f'{request.method} {request.path[:180]}'
                profile.device_info = request.META.get('HTTP_USER_AGENT', '')[:500]
                profile.save(update_fields=['last_seen_at', 'last_action', 'device_info'])
        return response
