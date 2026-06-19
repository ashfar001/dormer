from io import BytesIO
from pathlib import Path

from django.core.files.base import ContentFile
from PIL import Image, UnidentifiedImageError


def compress_image_field(instance, field_name='file', max_size=(1600, 1600), quality=78):
    field = getattr(instance, field_name)
    if not field or str(field.name).lower().endswith('.pdf'):
        return False

    try:
        field.open('rb')
        image = Image.open(field)
        image.load()
    except (UnidentifiedImageError, OSError):
        return False

    image.thumbnail(max_size)
    if image.mode not in ('RGB', 'L'):
        image = image.convert('RGB')

    buffer = BytesIO()
    image.save(buffer, format='JPEG', quality=quality, optimize=True)
    original_stem = Path(field.name).stem
    field.save(f'{original_stem}.jpg', ContentFile(buffer.getvalue()), save=False)
    instance.file_size = field.size
    instance.compressed = True
    instance.save(update_fields=[field_name, 'file_size', 'compressed'])
    return True
