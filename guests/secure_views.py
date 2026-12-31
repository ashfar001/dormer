from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404

from accounts.permissions import Role, is_global_admin, staff_profile_for
from audit.utils import log_action

from .models import GuestDocument, GuestLivePhoto


def _can_access(user, property_obj):
    """IDs and photos are for the people who check guests in: the property's
    front desk and admins. Cleaners, accountants and managers have no need of
    them."""
    if is_global_admin(user):
        return True
    profile = staff_profile_for(user)
    return bool(
        profile and profile.property_id == property_obj.id
        and profile.role in (Role.RECEPTIONIST, Role.PROPERTY_ADMIN)
    )


@login_required
def document(request, pk):
    document_obj = get_object_or_404(GuestDocument.objects.select_related('property', 'guest'), pk=pk)
    if not _can_access(request.user, document_obj.property):
        raise Http404
    log_action(request, 'secure.document_viewed', obj=document_obj, property=document_obj.property)
    return FileResponse(document_obj.file.open('rb'), as_attachment=False, filename=document_obj.original_filename)


@login_required
def live_photo(request, pk):
    photo = get_object_or_404(GuestLivePhoto.objects.select_related('property', 'guest'), pk=pk)
    if not _can_access(request.user, photo.property):
        raise Http404
    log_action(request, 'secure.live_photo_viewed', obj=photo, property=photo.property)
    return FileResponse(photo.file.open('rb'), as_attachment=False, filename=photo.original_filename or 'live-photo.jpg')
