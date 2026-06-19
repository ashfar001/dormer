from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404

from audit.utils import log_action

from .models import GuestDocument, GuestLivePhoto


def _can_access(user, property_obj):
    if user.is_superuser:
        return True
    profile = getattr(user, 'staff_profile', None)
    return bool(profile and profile.property_id == property_obj.id)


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
