from django.utils import timezone

from guests.models import GuestCheckinSession
from properties.models import Property


def shell_context(request):
    property_obj = None
    pending_reception_count = 0
    if getattr(request, 'user', None) and request.user.is_authenticated:
        property_obj = getattr(getattr(request.user, 'staff_profile', None), 'property', None)
        sessions = GuestCheckinSession.objects.pending().filter(status=GuestCheckinSession.Status.PENDING_RECEPTION)
        if property_obj and not request.user.is_superuser:
            sessions = sessions.filter(property=property_obj)
        pending_reception_count = sessions.count()
    if property_obj is None:
        property_obj = Property.objects.first()
    return {
        'current_property': property_obj,
        'current_date': timezone.localdate(),
        'pending_reception_count': pending_reception_count,
    }
