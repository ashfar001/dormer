"""
Private storage backends for guest-sensitive files (ID proofs, passports,
visas, live photographs).

These files must never be reachable through a public URL and must never be
stored inside the Git working tree in production. The concrete backend and
location are controlled entirely by environment variables (see
dormer/settings.py); nothing here hard-codes a repo-relative path.

- PRIVATE_STORAGE_BACKEND=filesystem (default): writes to PRIVATE_MEDIA_ROOT,
  a plain server-local directory that must be outside the repo in
  production (enforced by the system check in guests/checks.py).
- PRIVATE_STORAGE_BACKEND=s3: writes to a private (non-public) S3-compatible
  bucket via boto3. boto3 is only imported when this backend is actually
  selected, so it is not a hard dependency for the default filesystem setup.
"""
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage
from django.utils.deconstruct import deconstructible


@deconstructible
class PrivateMediaStorage(FileSystemStorage):
    """Server-local private storage. `.url()` is disabled outright — Django's
    FileSystemStorage silently falls back to MEDIA_URL when base_url=None,
    which would build a misleading (if harmless) link, so we override the
    method itself to fail loudly instead. Files are only ever served by the
    authenticated Guest Files / secure views streaming bytes directly."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('location', settings.PRIVATE_MEDIA_ROOT)
        super().__init__(*args, **kwargs)

    def url(self, name):
        raise ValueError(
            'Private guest file storage does not expose public URLs. '
            'Serve files through the authenticated Guest Files views.'
        )


@deconstructible
class PrivateS3Storage(Storage):
    """Minimal private object-storage backend for guest documents.

    Objects are always written with a private ACL. There is no public
    read access and this class deliberately does not implement `.url()`
    with a real URL — Guest Files are only ever served by streaming bytes
    through the authenticated Django views (guests/secure_views.py,
    guests/vault_views.py), never via a redirect to the bucket.
    """

    def __init__(self, bucket_name=None, region_name=None, endpoint_url=None,
                 access_key=None, secret_key=None, **kwargs):
        self.bucket_name = bucket_name or settings.PRIVATE_STORAGE_BUCKET
        self.region_name = region_name or settings.PRIVATE_STORAGE_REGION
        self.endpoint_url = endpoint_url or settings.PRIVATE_STORAGE_ENDPOINT_URL
        self.access_key = access_key or settings.PRIVATE_STORAGE_ACCESS_KEY
        self.secret_key = secret_key or settings.PRIVATE_STORAGE_SECRET_KEY
        self._client_cache = None
        super().__init__(**kwargs)

    def _client(self):
        if self._client_cache is not None:
            return self._client_cache
        try:
            import boto3
        except ImportError as exc:
            raise ImproperlyConfigured(
                "PRIVATE_STORAGE_BACKEND=s3 requires the 'boto3' package. "
                "Install it with `pip install boto3` on the server that runs this backend."
            ) from exc
        if not self.bucket_name:
            raise ImproperlyConfigured('PRIVATE_STORAGE_BUCKET must be set when PRIVATE_STORAGE_BACKEND=s3.')
        kwargs = {'region_name': self.region_name or None}
        if self.endpoint_url:
            kwargs['endpoint_url'] = self.endpoint_url
        if self.access_key and self.secret_key:
            kwargs['aws_access_key_id'] = self.access_key
            kwargs['aws_secret_access_key'] = self.secret_key
        self._client_cache = boto3.client('s3', **kwargs)
        return self._client_cache

    def _save(self, name, content):
        content.seek(0)
        self._client().put_object(
            Bucket=self.bucket_name,
            Key=name,
            Body=content.read(),
            ACL='private',
        )
        return name

    def _open(self, name, mode='rb'):
        response = self._client().get_object(Bucket=self.bucket_name, Key=name)
        return ContentFile(response['Body'].read(), name=name)

    def exists(self, name):
        from botocore.exceptions import ClientError
        try:
            self._client().head_object(Bucket=self.bucket_name, Key=name)
            return True
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey'):
                return False
            raise

    def size(self, name):
        response = self._client().head_object(Bucket=self.bucket_name, Key=name)
        return response['ContentLength']

    def delete(self, name):
        self._client().delete_object(Bucket=self.bucket_name, Key=name)

    def url(self, name):
        raise NotImplementedError(
            'Private object storage does not expose public URLs. '
            'Serve guest files through the authenticated Guest Files views.'
        )


def get_private_storage():
    """Storage factory used as `storage=` on GuestDocument/GuestLivePhoto.

    Passing a callable (rather than an instance) lets the backend be chosen
    at access time from settings/env, and keeps Django migrations stable
    regardless of which backend is active on a given deployment.
    """
    backend = getattr(settings, 'PRIVATE_STORAGE_BACKEND', 'filesystem')
    if backend == 's3':
        return PrivateS3Storage()
    return PrivateMediaStorage()
