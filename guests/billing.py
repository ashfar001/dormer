"""Builds the guest folio (itemized bill) shared by the on-screen checkout
bill, the PDF invoice, and the checkout balance calculation.

Previously the invoice hard-coded ₹0.00 lines for Laundry/Snacks/Other
charges — this module replaces those with the guest's actual inventory
purchases, grouped by their real product category.
"""

from datetime import datetime, time
from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from finance.models import Payment
from inventory.models import GuestPurchase, InventoryItem


def _stay_window(stay):
    """(start, end) datetimes of a stay; end is None while it's still open."""
    start = timezone.make_aware(datetime.combine(stay.check_in_date, time.min))
    return start, stay.checked_out_at


def stay_purchases(stay):
    """POS bills that belong on *this* stay's bill.

    A returning guest's purchases from an earlier visit must not show up on
    the new one: only bills linked to this stay, bills made during it, and any
    open bill still owed (checkout settles those whatever stay they began on).
    """
    start, end = _stay_window(stay)
    during = Q(stay__isnull=True, created_at__gte=start)
    if end:
        during &= Q(created_at__lte=end)
    return GuestPurchase.objects.filter(
        Q(stay=stay) | Q(payment_status=GuestPurchase.PaymentStatus.PENDING) | during,
        guest=stay.guest,
    )


def stay_payments(stay):
    """Payments that count towards *this* stay: ones recorded against it, plus
    guest-level payments (e.g. POS sales paid at the till) made during it. A
    payment for another stay never counts, so a returning guest's old payment
    can't wipe out the new stay's balance."""
    start, end = _stay_window(stay)
    during = Q(stay__isnull=True, guest=stay.guest, property=stay.property, paid_at__gte=start)
    if end:
        during &= Q(paid_at__lte=end)
    return Payment.objects.filter(Q(stay=stay) | during)


def build_folio(stay, purchase_statuses=None):
    """Return a dict describing every charge and payment on *stay*.

    By default every inventory purchase the guest has made is itemized
    (a full statement, used by the PDF invoice). Pass
    ``purchase_statuses=[GuestPurchase.PaymentStatus.PENDING]`` to itemize
    only what's still unpaid — used for the checkout screen, where already
    POS-settled purchases shouldn't inflate the amount still owed.

    Keys:
        room_line: {'label', 'amount'} or None if no room price is set yet.
        purchase_lines: list of {'label', 'amount'} grouped by product category.
        purchase_total: Decimal — sum of purchase_lines.
        subtotal: Decimal — room + purchases, before any discount.
        discount_line: {'label', 'amount'} or None — a verified loyalty
            redemption for this stay, if any (see loyalty app).
        discount_total: Decimal — same amount as discount_line, or 0.
        grand_total: Decimal — subtotal minus any discount.
        payments: queryset of collected Payments against this stay/guest.
        amount_paid: Decimal — sum of collected payments.
        balance_due: Decimal — grand_total - amount_paid.
    """
    room_total = stay.room_charge_total
    room_line = None
    if room_total is not None:
        nights_label = f'{stay.stay_nights} night{"s" if stay.stay_nights != 1 else ""}'
        room_line = {'label': f'Room charges ({nights_label} @ ₹{stay.room_price})', 'amount': room_total}

    purchases_qs = stay_purchases(stay)
    if purchase_statuses:
        purchases_qs = purchases_qs.filter(payment_status__in=purchase_statuses)
    category_totals = (
        purchases_qs
        .values('items__product__category')
        .annotate(total=Sum('items__total_price'))
        .order_by('items__product__category')
    )
    category_labels = dict(InventoryItem.Category.choices)

    purchase_lines = []
    for row in category_totals:
        category = row['items__product__category']
        amount = row['total'] or Decimal('0')
        if category is None or amount == 0:
            continue
        purchase_lines.append({'label': category_labels.get(category, category), 'amount': amount})

    purchase_total = sum((line['amount'] for line in purchase_lines), Decimal('0'))
    subtotal = (room_total or Decimal('0')) + purchase_total

    # A verified loyalty redemption (loyalty app) reduces the bill. There is
    # no separate persisted invoice/discount-line model — the CouponRedemption
    # row itself, once VERIFIED, is the source of truth applied here. Local
    # import: guests doesn't otherwise depend on loyalty, and this keeps that
    # dependency confined to the one place it's actually needed. The same
    # helper backs guests/services.py::compute_stay_balance so the checkout
    # screen, the actual checkout transaction, and the invoice never disagree.
    from loyalty.services import apply_discount_to_subtotal

    redemption, discount_total, grand_total = apply_discount_to_subtotal(subtotal, stay)
    discount_line = None
    if redemption:
        discount_line = {
            'label': f'Loyalty discount ({redemption.discount_percent_applied}% — {redemption.tier.name})',
            'amount': discount_total,
        }

    # Payments can be tied directly to the stay (room charges settled at
    # checkout) or to the guest (POS purchases paid in cash/UPI/card at the
    # till during this stay) — both count against what's owed.
    payments = stay_payments(stay).filter(status=Payment.Status.COLLECTED).order_by('-paid_at')
    if purchase_statuses:
        # A payment that settled a POS bill left out of this folio (e.g. an
        # open bill already paid at the till) covers that bill, not this
        # stay's charges — counting it would understate the balance due.
        payments = payments.exclude(
            Q(stay__isnull=True)
            & Q(guest_purchases__isnull=False)
            & ~Q(guest_purchases__payment_status__in=purchase_statuses)
        ).distinct()
    amount_paid = payments.aggregate(total=Sum('amount'))['total'] or Decimal('0')
    balance_due = grand_total - amount_paid

    return {
        'room_line': room_line,
        'purchase_lines': purchase_lines,
        'purchase_total': purchase_total,
        'subtotal': subtotal,
        'discount_line': discount_line,
        'discount_total': discount_total,
        'grand_total': grand_total,
        'payments': payments,
        'amount_paid': amount_paid,
        'balance_due': balance_due,
    }


def outstanding_balances(stays):
    """{stay_id: still owed} for *stays* (guests in house now).

    The same sum as ``build_folio`` for each one, in a handful of queries.
    """
    from loyalty.models import CouponRedemption

    stays = list(stays)
    guest_ids = {stay.guest_id for stay in stays}
    pending = GuestPurchase.PaymentStatus.PENDING
    tabs = dict(
        GuestPurchase.objects.filter(guest_id__in=guest_ids, payment_status=pending)
        .order_by().values_list('guest_id').annotate(Sum('total'))
    )
    discounts = dict(
        CouponRedemption.objects.filter(
            stay__in=[stay.pk for stay in stays], status=CouponRedemption.Status.VERIFIED,
        ).values_list('stay_id', 'discount_percent_applied')
    )
    collected = Payment.objects.filter(status=Payment.Status.COLLECTED)
    paid = dict(
        collected.filter(stay__in=[stay.pk for stay in stays]).order_by().values_list('stay_id').annotate(Sum('amount'))
    )
    loose = {}  # paid by the guest without naming the stay, and not for a shop sale
    for payment in collected.filter(stay__isnull=True, guest_id__in=guest_ids, guest_purchases__isnull=True):
        loose.setdefault(payment.guest_id, []).append(payment)

    balances = {}
    for stay in stays:
        owed = (stay.room_charge_total or Decimal('0')) + (tabs.get(stay.guest_id) or Decimal('0'))
        owed -= (owed * discounts.get(stay.pk, Decimal('0')) / Decimal('100')).quantize(Decimal('0.01'))
        start, _end = _stay_window(stay)
        owed -= paid.get(stay.pk) or Decimal('0')
        owed -= sum(
            (p.amount for p in loose.get(stay.guest_id, []) if p.property_id == stay.property_id and p.paid_at >= start),
            Decimal('0'),
        )
        balances[stay.pk] = max(owed, Decimal('0'))
    return balances
