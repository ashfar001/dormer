"""POS sale transitions: pay-now sales and guest open bills (tabs).

A guest with an active stay has at most one open bill per property — a
``GuestPurchase`` with ``payment_status=PENDING``. Each later purchase is
appended to it as another round of line items until it's settled here at
the POS, or swept up by ``guests.services.checkout_stay`` at checkout.

All functions expect to run inside ``transaction.atomic()``; the product
and bill rows they touch are locked with ``select_for_update``.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from finance.models import Payment

from .models import GuestPurchase, GuestPurchaseItem, InventoryItem, InventoryTransaction


def lock_sale_lines(property_obj, quantities):
    """Lock and return ``[(product, quantity), ...]`` for ``{product_id: qty}``."""
    products = list(
        InventoryItem.objects.select_for_update().filter(
            pk__in=quantities.keys(), property=property_obj, is_archived=False, is_active=True,
        )
    )
    if len(products) != len(quantities):
        found = {p.pk for p in products}
        missing = next(pk for pk in quantities if pk not in found)
        raise ValidationError(f'Product ID {missing} not found.')
    return [(product, quantities[product.pk]) for product in products]


def create_pos_payment(property_obj, guest, total, payment_method, notes, staff):
    """Record the finance-side payment for a POS sale, with model validation.

    Never tied to a stay: POS payments cover purchases, and
    ``compute_stay_balance`` only counts stay payments against room charges.
    """
    finance_method = {
        GuestPurchase.PaymentMethod.CASH: Payment.Method.CASH,
        GuestPurchase.PaymentMethod.UPI: Payment.Method.UPI,
        GuestPurchase.PaymentMethod.CARD: Payment.Method.CARD,
    }.get(payment_method, Payment.Method.CASH)
    payment = Payment(
        property=property_obj,
        guest=guest,
        amount=total,
        method=finance_method,
        status=Payment.Status.COLLECTED,
        reference='Inventory sale',
        notes=notes or 'Guest convenience product purchase',
        collected_by=staff,
    )
    payment.full_clean()
    payment.save()
    return payment


def record_sale_lines(purchase, lines, property_obj, guest, payment, staff):
    """Create purchase line items and stock movements for locked products.

    Every line in one call shares the same ``added_at``, which is what
    groups them into a single round on an open bill.
    """
    now = timezone.now()
    for product, quantity in lines:
        if product.current_stock < quantity:
            raise ValidationError(f'Only {product.current_stock} {product.unit} of {product.name} in stock.')
        GuestPurchaseItem.objects.create(
            purchase=purchase,
            product=product,
            quantity=quantity,
            unit_price=product.selling_price,
            total_price=product.selling_price * quantity,
            added_at=now,
            added_by=staff,
        )
        InventoryTransaction.objects.create(
            property=property_obj,
            item=product,
            movement_type=InventoryTransaction.MovementType.SALE,
            quantity=quantity,
            reason=InventoryTransaction.Reason.SOLD_TO_GUEST,
            guest=guest,
            payment=payment,
            created_by=staff,
            notes=f'Sale bill {purchase.bill_number}',
        )


def active_stay_for(guest, property_obj):
    from guests.models import GuestStay

    return (
        GuestStay.objects.filter(guest=guest, property=property_obj, status=GuestStay.Status.APPROVED)
        .select_related('bed', 'bed__room')
        .order_by('-approved_at', '-pk')
        .first()
    )


def get_open_bill(property_obj, guest):
    """Return the guest's open bill at this property (locked), or None.

    Older data can hold several pending purchases for one guest (every
    "room bill" sale used to be its own bill); those are folded into the
    newest one here so the guest only ever has a single open bill.
    """
    bills = list(
        GuestPurchase.objects.select_for_update()
        .filter(property=property_obj, guest=guest, payment_status=GuestPurchase.PaymentStatus.PENDING)
        .order_by('-created_at', '-pk')
    )
    if not bills:
        return None
    bill, older = bills[0], bills[1:]
    if older:
        older_ids = [b.pk for b in older]
        GuestPurchaseItem.objects.filter(purchase_id__in=older_ids).update(purchase=bill)
        bill.discount += sum((b.discount for b in older), Decimal('0'))
        if bill.stay_id is None:
            bill.stay_id = next((b.stay_id for b in older if b.stay_id), None)
        bill.save(update_fields=['discount', 'stay'])
        GuestPurchase.objects.filter(pk__in=older_ids).delete()
        bill.recalculate()
    return bill


def _refresh_stay_label(stay):
    """An open bill is part of what a stay owes, so its Paid label follows it."""
    from guests.services import refresh_payment_status

    refresh_payment_status(stay)


def add_to_open_bill(property_obj, guest, lines, staff):
    """Append *lines* to the guest's open bill, opening one if needed."""
    if guest is None:
        raise ValidationError('Select a guest to add items to an open bill. Walk-ins pay now.')
    stay = active_stay_for(guest, property_obj)
    if stay is None:
        raise ValidationError(f'{guest.name} has no active stay here, so they need to pay now.')
    bill = get_open_bill(property_obj, guest)
    if bill is None:
        bill = GuestPurchase.objects.create(
            property=property_obj,
            guest=guest,
            stay=stay,
            staff=staff,
            bill_number=GuestPurchase.next_bill_number(),
            payment_method=GuestPurchase.PaymentMethod.ROOM_BILL,
            payment_status=GuestPurchase.PaymentStatus.PENDING,
        )
    elif bill.stay_id != stay.pk:
        bill.stay = stay
        bill.save(update_fields=['stay', 'updated_at'])
    record_sale_lines(bill, lines, property_obj, guest, None, staff)
    bill.recalculate()
    _refresh_stay_label(stay)
    return bill


def settle_bill(bill, payment_method, discount, notes, staff):
    """Take payment for an open *bill* (locked) and mark it collected."""
    if payment_method not in (
        GuestPurchase.PaymentMethod.CASH, GuestPurchase.PaymentMethod.UPI, GuestPurchase.PaymentMethod.CARD,
    ):
        raise ValidationError('Choose Cash, UPI or Card to settle a bill.')
    bill.discount = discount
    bill.recalculate()
    payment = None
    if bill.total > 0:
        payment = create_pos_payment(bill.property, bill.guest, bill.total, payment_method, notes, staff)
        InventoryTransaction.objects.filter(notes=f'Sale bill {bill.bill_number}', payment__isnull=True).update(payment=payment)
    bill.payment = payment
    bill.payment_method = payment_method
    bill.payment_status = GuestPurchase.PaymentStatus.COLLECTED
    bill.settled_at = timezone.now()
    bill.settled_by = staff
    bill.save(update_fields=[
        'payment', 'payment_method', 'payment_status', 'settled_at', 'settled_by', 'updated_at',
    ])
    if bill.stay_id:
        _refresh_stay_label(bill.stay)
    return bill


def settle_open_bill(property_obj, guest, payment_method, discount, notes, staff):
    bill = get_open_bill(property_obj, guest)
    if bill is None:
        raise ValidationError('This guest has no open bill.')
    return settle_bill(bill, payment_method, discount, notes, staff)


def sell_now(property_obj, guest, lines, payment_method, discount, notes, staff, include_open_bill=False):
    """A pay-now sale. With *include_open_bill*, the new items are added to the
    guest's open bill and the whole bill is paid in one go, keeping its
    bill number."""
    if include_open_bill and guest is not None:
        bill = get_open_bill(property_obj, guest)
        if bill is not None:
            if lines:
                record_sale_lines(bill, lines, property_obj, guest, None, staff)
            return settle_bill(bill, payment_method, discount, notes, staff)
    if not lines:
        raise ValidationError('Cart is empty.')

    subtotal = sum((p.selling_price * q for p, q in lines), Decimal('0'))
    total = max(subtotal - discount, Decimal('0'))
    payment = None
    if total > 0:
        payment = create_pos_payment(property_obj, guest, total, payment_method, notes, staff)
    purchase = GuestPurchase.objects.create(
        property=property_obj,
        guest=guest,
        staff=staff,
        payment=payment,
        bill_number=GuestPurchase.next_bill_number(),
        subtotal=subtotal,
        discount=discount,
        total=total,
        payment_method=payment_method,
        payment_status=GuestPurchase.PaymentStatus.COLLECTED,
        settled_at=timezone.now(),
        settled_by=staff,
    )
    record_sale_lines(purchase, lines, property_obj, guest, payment, staff)
    return purchase
