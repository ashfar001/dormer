from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import render

from .models import Bed, Room


@login_required
def rooms_beds(request):
    property_obj = getattr(getattr(request.user, 'staff_profile', None), 'property', None)
    rooms = Room.objects.prefetch_related('beds').select_related('property', 'floor').annotate(
        capacity=Count('beds'),
        occupied_count=Count('beds', filter=Q(beds__status=Bed.Status.OCCUPIED)),
        available_count=Count('beds', filter=Q(beds__status=Bed.Status.AVAILABLE)),
        cleaning_count=Count('beds', filter=Q(beds__status=Bed.Status.CLEANING)),
        maintenance_count=Count('beds', filter=Q(beds__status=Bed.Status.MAINTENANCE)),
        reserved_count=Count('beds', filter=Q(beds__status=Bed.Status.RESERVED)),
    )
    if property_obj and not request.user.is_superuser:
        rooms = rooms.filter(property=property_obj)
    beds = Bed.objects.select_related('room', 'room__property')
    if property_obj and not request.user.is_superuser:
        beds = beds.filter(room__property=property_obj)
    bed_counts = {row['status']: row['total'] for row in beds.values('status').annotate(total=Count('id'))}
    return render(request, 'properties/rooms_beds.html', {
        'rooms': rooms,
        'total_beds': beds.count(),
        'available_beds': bed_counts.get(Bed.Status.AVAILABLE, 0),
        'occupied_beds': bed_counts.get(Bed.Status.OCCUPIED, 0),
        'cleaning_beds': bed_counts.get(Bed.Status.CLEANING, 0),
        'maintenance_beds': bed_counts.get(Bed.Status.MAINTENANCE, 0),
        'reserved_beds': bed_counts.get(Bed.Status.RESERVED, 0),
    })
