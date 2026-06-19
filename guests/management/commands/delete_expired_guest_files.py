from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from audit.models import AuditLog
from guests.models import GuestDocument, GuestLivePhoto


class Command(BaseCommand):
    help = 'Delete guest ID proofs and live photos older than the configured retention period.'

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(days=getattr(settings, 'GUEST_FILE_RETENTION_DAYS', 180))
        deleted_documents = self._delete_files(
            GuestDocument.objects.filter(delete_after__lt=timezone.now())
            | GuestDocument.objects.filter(delete_after__isnull=True, created_at__lt=cutoff),
            'retention.document_deleted',
        )
        deleted_photos = self._delete_files(
            GuestLivePhoto.objects.filter(delete_after__lt=timezone.now())
            | GuestLivePhoto.objects.filter(delete_after__isnull=True, captured_at__lt=cutoff),
            'retention.live_photo_deleted',
        )
        self.stdout.write(self.style.SUCCESS(
            f'Deleted {deleted_documents} document(s) and {deleted_photos} live photo(s).'
        ))

    def _delete_files(self, queryset, action):
        count = 0
        for record in queryset.select_related('property'):
            label = str(record)
            property_obj = record.property
            if record.file:
                record.file.delete(save=False)
            record.delete()
            AuditLog.objects.create(action=action, property=property_obj, object_label=label)
            count += 1
        return count
