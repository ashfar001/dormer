"""Builds the guest folio (itemized bill) shared by the on-screen checkout
bill, the PDF invoice, and the checkout balance calculation.

Previously the invoice hard-coded ₹0.00 lines for Laundry/Snacks/Other
charges — this module replaces those with the guest's actual inventory
purchases, grouped by their real product category.
"""

from decimal import Decimal

from django.db.models import Q, Sum

from finance.models import Payment
from inventory.models import GuestPurchase, InventoryItem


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

    purchases_qs = GuestPurchase.objects.filter(guest=stay.guest)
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
    # till) — both count against what's owed.
    payments = Payment.objects.filter(
        Q(stay=stay) | Q(guest=stay.guest, property=stay.property),
        status=Payment.Status.COLLECTED,
    ).order_by('-paid_at')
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
