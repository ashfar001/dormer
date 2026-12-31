"""What the Stay Calendar does by dragging: locking beds for some nights."""

import datetime

from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from accounts.permissions import Role, role_required, scope_queryset

from .locks import create_lock, move_lock, remove_lock
from .models import BedLock


def json_error(message, status=400):
    return JsonResponse({'ok': False, 'error': message}, status=status)


def read_beds_and_dates(data):
    """``([bed ids], start, end)`` from a posted form, or a ValidationError."""
    try:
        beds = list(dict.fromkeys(int(pk) for pk in data.getlist('beds')))
        start, end = (datetime.date.fromisoformat(data.get(name, '')) for name in ('start', 'end'))
    except ValueError:
        raise ValidationError('Choose the beds and dates again.') from None
    if not beds:
        raise ValidationError('Choose at least one bed.')
    if (end - start).days > 366:
        raise ValidationError('Choose one year or less.')
    return beds, start, end


@role_required(Role.RECEPTIONIST, require_property=True)
@require_POST
def add_lock(request):
    try:
        beds, start, end = read_beds_and_dates(request.POST)
        create_lock(request.active_property, beds, start, end, request.POST.get('reason', ''), request.user, request)
    except ValidationError as exc:
        return json_error(exc.messages[0])
    return JsonResponse({'ok': True, 'message': f'{len(beds)} bed{"" if len(beds) == 1 else "s"} locked.'})


@role_required(Role.RECEPTIONIST)
@require_POST
def change_lock(request, pk):
    lock = get_object_or_404(scope_queryset(request, BedLock.objects.all()), pk=pk)
    try:
        beds, start, end = read_beds_and_dates(request.POST)
        move_lock(lock, beds, start, end, request)
    except ValidationError as exc:
        return json_error(exc.messages[0])
    return JsonResponse({'ok': True, 'message': 'Lock moved.'})


@role_required(Role.RECEPTIONIST)
@require_POST
def delete_lock(request, pk):
    remove_lock(get_object_or_404(scope_queryset(request, BedLock.objects.select_related('property')), pk=pk), request)
    return JsonResponse({'ok': True, 'message': 'Unlocked.'})
