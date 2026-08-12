from pathlib import Path

from django.conf import settings
from django.core.checks import Error, register


@register()
def private_storage_location_check(app_configs, **kwargs):
    """Guard against sensitive guest files landing back inside the Git
    working tree in production. Runs on every `manage.py check` (also
    invoked automatically by `runserver`/`migrate`)."""
    errors = []
    if settings.DEBUG or getattr(settings, 'TESTING', False):
        return errors

    backend = getattr(settings, 'PRIVATE_STORAGE_BACKEND', 'filesystem')
    if backend == 's3':
        if not getattr(settings, 'PRIVATE_STORAGE_BUCKET', ''):
            errors.append(Error(
                'PRIVATE_STORAGE_BACKEND=s3 but PRIVATE_STORAGE_BUCKET is not set.',
                hint='Set the PRIVATE_STORAGE_BUCKET environment variable to a private bucket name.',
                id='guests.E002',
            ))
        return errors

    try:
        root = Path(settings.PRIVATE_MEDIA_ROOT).resolve()
        base_dir = Path(settings.BASE_DIR).resolve()
    except (TypeError, ValueError):
        return errors

    if root == base_dir or base_dir in root.parents:
        errors.append(Error(
            'PRIVATE_MEDIA_ROOT resolves inside the project repository (BASE_DIR) with DEBUG=False.',
            hint=(
                'Guest ID proofs, passports, visas, and live photos must never live inside the Git '
                'working tree in production. Set the PRIVATE_MEDIA_ROOT environment variable to a path '
                'outside the repository (e.g. a mounted persistent disk), or set '
                'PRIVATE_STORAGE_BACKEND=s3 with PRIVATE_STORAGE_BUCKET configured.'
            ),
            id='guests.E001',
        ))
    return errors
