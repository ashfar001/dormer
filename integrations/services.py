from django.db.models import Q

from .models import DynamicRateRule


def suggest_rate(property_obj, date, room_gender=''):
    """Suggest a room rate for *date* from any matching active DynamicRateRule.

    Applies the rule's own occupancy-based calculate_rate() using the
    property's current occupancy. Returns None if no rule matches — callers
    should fall back to their normal manual pricing in that case. This only
    ever produces a hint; nothing auto-applies it to a stay/booking.
    """
    from properties.models import Bed

    rules = DynamicRateRule.objects.filter(
        property=property_obj, is_active=True, date_from__lte=date, date_to__gte=date,
    )
    if room_gender:
        rules = rules.filter(Q(room_gender='') | Q(room_gender=room_gender))
    rule = rules.order_by('-date_from').first()
    if rule is None:
        return None

    beds = Bed.objects.filter(room__property=property_obj)
    total = beds.count()
    occupied = beds.filter(status=Bed.Status.OCCUPIED).count()
    occupancy_percent = round((occupied / total) * 100) if total else 0
    return rule.calculate_rate(occupancy_percent)
