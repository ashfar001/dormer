from .models import AuditLog


def log_action(request=None, action='', obj=None, property=None, metadata=None):
    actor = None
    ip_address = None
    user_agent = ''
    if request is not None:
        user = getattr(request, 'user', None)
        if user and user.is_authenticated:
            actor = user
        ip_address = request.META.get('REMOTE_ADDR')
        user_agent = request.META.get('HTTP_USER_AGENT', '')

    return AuditLog.objects.create(
        actor=actor,
        property=property,
        action=action,
        object_label=str(obj)[:220] if obj else '',
        ip_address=ip_address,
        user_agent=user_agent,
        metadata=metadata or {},
    )
