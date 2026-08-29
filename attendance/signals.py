from django.db.models.signals import post_save
from django.dispatch import receiver

from accounts.models import StaffProfile

from .models import StaffPropertyAssignment


@receiver(post_save, sender=StaffProfile)
def sync_property_assignment(sender, instance, update_fields=None, **kwargs):
    """Keep StaffPropertyAssignment in step with StaffProfile.property.

    Staff/admins assign a property via the Staff form (StaffProfile.property),
    not through the attendance module directly, so without this the
    attendance widget shows "no active property assignments" even though a
    property was assigned.
    """
    if update_fields is not None and not {'property', 'attendance_enabled'} & set(update_fields):
        # e.g. StaffActivityMiddleware's per-request last_seen_at/last_action
        # update — irrelevant to attendance assignment, skip the extra queries.
        return

    active_qs = StaffPropertyAssignment.objects.filter(staff=instance, is_active=True)
    if instance.attendance_enabled and instance.property_id:
        active_qs.exclude(property=instance.property).update(is_active=False)
        StaffPropertyAssignment.objects.update_or_create(
            staff=instance, property=instance.property, defaults={'is_active': True},
        )
    else:
        active_qs.update(is_active=False)
