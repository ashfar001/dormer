from django.core.management.base import BaseCommand

from guests.image_utils import compress_image_field
from guests.models import GuestDocument, GuestLivePhoto


class Command(BaseCommand):
    help = 'Compress uncompressed guest ID proofs and live photos.'

    def handle(self, *args, **options):
        count = 0
        for document in GuestDocument.objects.filter(compressed=False):
            count += int(compress_image_field(document))
        for photo in GuestLivePhoto.objects.filter(compressed=False):
            count += int(compress_image_field(photo))
        self.stdout.write(self.style.SUCCESS(f'Compressed {count} image(s).'))
