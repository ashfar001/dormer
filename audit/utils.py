from .models import AuditLog


def _client_ip(request):
    """Best-effort real client IP behind the Render proxy.

    SECURE_PROXY_SSL_HEADER already trusts X-Forwarded-* from the proxy in
    this deployment, so the first hop of X-Forwarded-For is the client;
    REMOTE_ADDR would otherwise just be the proxy's own address.
    """
    forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if forwarded_for:
        return forwarded_for.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def log_action(request=None, action='', obj=None, property=None, metadata=None):
    actor = None
    ip_address = None
    user_agent = ''
    if request is not None:
        user = getattr(request, 'user', None)
        if user and user.is_authenticated:
            actor = user
        ip_address = _client_ip(request)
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
