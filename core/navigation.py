from urllib.parse import urlsplit

from django.shortcuts import resolve_url
from django.utils.http import url_has_allowed_host_and_scheme


def safe_path(path, default=''):
    """*path* if it is a page of this site, else *default*."""
    path = path or ''
    if path.startswith('/') and url_has_allowed_host_and_scheme(path, allowed_hosts=None):
        return path
    return default


def came_from(request, default):
    """The page a form was opened from, so saving it (or Cancel) goes back there.

    The form carries it as a hidden ``next`` field.
    """
    default = resolve_url(default)
    if request.method == 'POST':
        return safe_path(request.POST.get('next'), default)
    referer = urlsplit(request.META.get('HTTP_REFERER', ''))
    if referer.netloc != request.get_host() or referer.path == request.path or referer.path.startswith('/accounts/'):
        return default
    return safe_path(referer.path + (f'?{referer.query}' if referer.query else ''), default)
