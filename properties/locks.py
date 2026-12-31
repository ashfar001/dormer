"""Locking beds for some nights: the only place BedLock is written."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from audit.utils import log_action

from .availability import assert_beds_free, lock_beds
from .models import BedLock


def _check(property_obj, bed_ids, start, end, exclude_lock=None):
    if end <= start:
        raise ValidationError('The last day must be after the first day.')
    beds = lock_beds(bed_ids)
    if not beds or len(beds) != len(set(bed_ids)):
        raise ValidationError('Choose at least one bed that still exists.')
    if any(bed.room.property_id != property_obj.pk or not bed.room.is_active for bed in beds):
        raise ValidationError('One of the beds does not belong to this property.')
    assert_beds_free(beds, start, end, exclude_lock=exclude_lock)
    return beds


@transaction.atomic
def create_lock(property_obj, bed_ids, start, end, reason, staff, request=None):
    if start < timezone.localdate():
        raise ValidationError('Choose today or a later day.')
    beds = _check(property_obj, bed_ids, start, end)
    lock = BedLock.objects.create(
        property=property_obj, start_date=start, end_date=end, reason=reason.strip()[:120], created_by=staff)
    lock.beds.set(beds)
    log_action(request, 'bed_lock.created', obj=lock, property=property_obj,
               metadata={'bed_ids': sorted(bed_ids), 'from': str(start), 'to': str(end)})
    return lock


@transaction.atomic
def move_lock(lock, bed_ids, start, end, request=None):
    lock = BedLock.objects.select_for_update(of=('self',)).select_related('property').get(pk=lock.pk)
    if start != lock.start_date and start < timezone.localdate():
        raise ValidationError('Choose today or a later day.')
    beds = _check(lock.property, bed_ids, start, end, exclude_lock=lock)
    lock.start_date, lock.end_date = start, end
    lock.save(update_fields=['start_date', 'end_date'])
    lock.beds.set(beds)
    log_action(request, 'bed_lock.moved', obj=lock, property=lock.property,
               metadata={'bed_ids': sorted(bed_ids), 'from': str(start), 'to': str(end)})
    return lock


@transaction.atomic
def remove_lock(lock, request=None):
    log_action(request, 'bed_lock.removed', obj=lock, property=lock.property, metadata={
        'bed_ids': list(lock.beds.values_list('pk', flat=True)), 'from': str(lock.start_date), 'to': str(lock.end_date)})
    lock.delete()
