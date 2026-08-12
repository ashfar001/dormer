import csv
from collections import defaultdict
from datetime import date as date_cls

from django.db.models import Count, F, Sum
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounts.permissions import Role, role_required, scope_queryset
from finance.models import Expense, Payment
from guests.models import GuestStay, GuestStayNote
from inventory.models import GuestPurchase, GuestPurchaseItem, InventoryItem, InventoryTransaction
from integrations.models import AIReportInsight
from properties.models import Bed

from .excel import render_workbook_xlsx
from .pdf import render_multi_table_pdf, render_table_pdf

REPORT_ROLES = (Role.ACCOUNTANT,)


def _date_range(request, default_days=30):
    today = timezone.localdate()
    date_from = request.GET.get('from') or (today - timezone.timedelta(days=default_days)).isoformat()
    date_to = request.GET.get('to') or today.isoformat()
    return date_from, date_to


def _month_bounds(today, months_back=0):
    """First/last day of the month `months_back` months before `today`."""
    year, month = today.year, today.month - months_back
    while month < 1:
        month += 12
        year -= 1
    first = date_cls(year, month, 1)
    next_month_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    last = date_cls(next_month_year, next_month, 1) - timezone.timedelta(days=1)
    return first, last


def _date_range_presets(today):
    """(label, from, to) tuples for the report page's quick-range links."""
    this_month_start, this_month_end = _month_bounds(today)
    last_month_start, last_month_end = _month_bounds(today, months_back=1)
    year_start = date_cls(today.year, 1, 1)
    return [
        ('This month', this_month_start.isoformat(), this_month_end.isoformat()),
        ('Last month', last_month_start.isoformat(), last_month_end.isoformat()),
        ('This year', year_start.isoformat(), today.isoformat()),
        ('Last 30 days', (today - timezone.timedelta(days=30)).isoformat(), today.isoformat()),
    ]


@role_required(*REPORT_ROLES)
def dashboard(request):
    beds = scope_queryset(request, Bed.objects.select_related('room', 'room__property'), field='room__property')
    stays = scope_queryset(request, GuestStay.objects.select_related('property'))
    payments = scope_queryset(request, Payment.objects.select_related('property'))
    expenses = scope_queryset(request, Expense.objects.select_related('property'))
    items = scope_queryset(request, InventoryItem.objects.select_related('property'))
    insights = scope_queryset(request, AIReportInsight.objects.select_related('property'))
    today = timezone.localdate()
    context = {
        'bed_status': beds.values('status').annotate(total=Count('id')).order_by('status'),
        'occupancy_total': beds.count(),
        'active_stays': stays.filter(status=GuestStay.Status.APPROVED).count(),
        'today_revenue': payments.filter(paid_at__date=today, status=Payment.Status.COLLECTED).aggregate(total=Sum('amount'))['total'] or 0,
        'today_expenses': expenses.filter(spent_at__date=today).aggregate(total=Sum('amount'))['total'] or 0,
        'low_stock_count': items.filter(is_active=True, current_stock__lte=F('low_stock_threshold')).count(),
        'today_checkins': stays.filter(check_in_date=today).count(),
        'today_checkouts': stays.filter(checkout_date=today).count(),
        'insights': insights[:6],
    }
    return render(request, 'reports/dashboard.html', context)


def _revenue_rows(request):
    date_from, date_to = _date_range(request)
    payments = scope_queryset(request, Payment.objects.filter(
        status=Payment.Status.COLLECTED, paid_at__date__gte=date_from, paid_at__date__lte=date_to,
    ))
    expenses = scope_queryset(request, Expense.objects.filter(
        spent_at__date__gte=date_from, spent_at__date__lte=date_to,
    ))
    by_method = payments.values('method').annotate(total=Sum('amount')).order_by('-total')
    by_category = expenses.values('category').annotate(total=Sum('amount')).order_by('-total')
    revenue_total = payments.aggregate(total=Sum('amount'))['total'] or 0
    expense_total = expenses.aggregate(total=Sum('amount'))['total'] or 0
    return date_from, date_to, by_method, by_category, revenue_total, expense_total


@role_required(*REPORT_ROLES)
def revenue_report(request):
    date_from, date_to, by_method, by_category, revenue_total, expense_total = _revenue_rows(request)
    return render(request, 'reports/revenue.html', {
        'date_from': date_from,
        'date_to': date_to,
        'by_method': by_method,
        'by_category': by_category,
        'revenue_total': revenue_total,
        'expense_total': expense_total,
        'net_total': revenue_total - expense_total,
    })


@role_required(*REPORT_ROLES)
def revenue_export(request):
    date_from, date_to, by_method, by_category, revenue_total, expense_total = _revenue_rows(request)
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="revenue_{date_from}_to_{date_to}.csv"'
    writer = csv.writer(response)
    writer.writerow(['Revenue by method', ''])
    writer.writerow(['Method', 'Amount'])
    for row in by_method:
        writer.writerow([row['method'], row['total']])
    writer.writerow([])
    writer.writerow(['Expenses by category', ''])
    writer.writerow(['Category', 'Amount'])
    for row in by_category:
        writer.writerow([row['category'], row['total']])
    writer.writerow([])
    writer.writerow(['Total revenue', revenue_total])
    writer.writerow(['Total expenses', expense_total])
    writer.writerow(['Net', revenue_total - expense_total])
    return response


@role_required(*REPORT_ROLES)
def revenue_export_pdf(request):
    date_from, date_to, by_method, by_category, revenue_total, expense_total = _revenue_rows(request)
    rows = [[row['method'], f"₹{row['total']}"] for row in by_method]
    rows.append(['— Expenses —', ''])
    rows += [[row['category'], f"₹{row['total']}"] for row in by_category]
    return render_table_pdf(
        title='Revenue & Expense Report',
        subtitle=f'{date_from} to {date_to}',
        headers=['Category', 'Amount'],
        rows=rows,
        totals_row=['Net', f'₹{revenue_total - expense_total}'],
        filename=f'revenue_{date_from}_to_{date_to}.pdf',
    )


_STOCK_IN_TYPES = (InventoryTransaction.MovementType.STOCK_IN, InventoryTransaction.MovementType.RETURN)
_STOCK_OUT_TYPES = (InventoryTransaction.MovementType.STOCK_OUT, InventoryTransaction.MovementType.SALE)
_WASTAGE_TYPES = (InventoryTransaction.MovementType.DAMAGED, InventoryTransaction.MovementType.EXPIRED)


def _item_stock_ledger(item, txns_for_item, date_from_d, date_to_d):
    """Opening/movement/closing quantities for one item over [date_from, date_to],
    read off the transaction ledger's own recorded `previous_stock`/`new_stock`
    rather than re-deriving them — so ``adjustment`` movements (which set an
    absolute value, not a delta) are handled correctly too."""
    before = [t for t in txns_for_item if t.movement_date.date() < date_from_d]
    in_range = [t for t in txns_for_item if date_from_d <= t.movement_date.date() <= date_to_d]
    up_to_end = before + in_range

    opening_qty = in_range[0].previous_stock if in_range else (before[-1].new_stock if before else item.current_stock)
    closing_qty = up_to_end[-1].new_stock if up_to_end else opening_qty

    stock_in_qty = sum(t.quantity for t in in_range if t.movement_type in _STOCK_IN_TYPES)
    sold_qty = sum(t.quantity for t in in_range if t.movement_type in _STOCK_OUT_TYPES)
    wastage_qty = sum(t.quantity for t in in_range if t.movement_type in _WASTAGE_TYPES)
    purchase_value = sum(
        t.quantity * (t.purchase_price or item.purchase_price)
        for t in in_range if t.movement_type in _STOCK_IN_TYPES
    )
    wastage_value = sum(
        t.quantity * item.purchase_price
        for t in in_range if t.movement_type in _WASTAGE_TYPES
    )
    return {
        'opening_qty': opening_qty,
        'stock_in_qty': stock_in_qty,
        'sold_qty': sold_qty,
        'wastage_qty': wastage_qty,
        'closing_qty': closing_qty,
        'purchase_value': purchase_value,
        'wastage_value': wastage_value,
    }


def _inventory_period_rows(request):
    """Everything a CA needs for one property's inventory & sales report
    over [date_from, date_to]: opening/closing stock, purchases in, sales
    out, wastage, and a sales register — all scoped to the chosen range
    instead of "right now"."""
    date_from, date_to = _date_range(request)
    date_from_d = date_cls.fromisoformat(date_from)
    date_to_d = date_cls.fromisoformat(date_to)

    items = list(scope_queryset(request, InventoryItem.objects.select_related('property', 'supplier')))
    txns = (
        scope_queryset(request, InventoryTransaction.objects.filter(item__in=items))
        .order_by('item_id', 'movement_date')
    )
    txns_by_item = defaultdict(list)
    for txn in txns:
        txns_by_item[txn.item_id].append(txn)

    item_ledgers = {item.pk: _item_stock_ledger(item, txns_by_item.get(item.pk, []), date_from_d, date_to_d) for item in items}

    category_labels = dict(InventoryItem.Category.choices)
    category_summary = defaultdict(lambda: defaultdict(lambda: 0))
    for item in items:
        ledger = item_ledgers[item.pk]
        row = category_summary[item.category]
        row['category_label'] = category_labels.get(item.category, item.category)
        for key, value in ledger.items():
            row[key] += value

    purchase_register = []
    wastage_register = []
    for item in items:
        ledger = item_ledgers[item.pk]
        if ledger['stock_in_qty']:
            purchase_register.append({
                'item': item, 'qty': ledger['stock_in_qty'], 'value': ledger['purchase_value'],
                'supplier': item.supplier.name if item.supplier else '—',
            })
        if ledger['wastage_qty']:
            wastage_register.append({'item': item, 'qty': ledger['wastage_qty'], 'value': ledger['wastage_value']})

    sale_items = list(scope_queryset(
        request,
        GuestPurchaseItem.objects.select_related('product', 'purchase', 'purchase__guest').filter(
            purchase__created_at__date__gte=date_from_d,
            purchase__created_at__date__lte=date_to_d,
            purchase__payment_status=GuestPurchase.PaymentStatus.COLLECTED,
        ),
        field='purchase__property',
    ).order_by('-purchase__created_at'))

    sales_by_product = defaultdict(lambda: {'qty': 0, 'revenue': 0})
    sales_by_item_id = defaultdict(lambda: {'qty': 0, 'revenue': 0})
    for line in sale_items:
        bucket = sales_by_product[line.product.name]
        bucket['qty'] += line.quantity
        bucket['revenue'] += line.total_price
        bucket['category'] = line.product.get_category_display()
        item_bucket = sales_by_item_id[line.product_id]
        item_bucket['qty'] += line.quantity
        item_bucket['revenue'] += line.total_price

    # Every item and its category, with how much of it is/was in stock, its
    # purchase/selling price, and the total ₹ moved on each side (purchase
    # value in, sale amount out) — the per-item ledger, not just the
    # category rollup above.
    item_detail_rows = sorted(
        (
            {
                'item': item,
                'category_label': category_labels.get(item.category, item.category),
                'opening_qty': item_ledgers[item.pk]['opening_qty'],
                'stock_in_qty': item_ledgers[item.pk]['stock_in_qty'],
                'sold_qty': item_ledgers[item.pk]['sold_qty'],
                'wastage_qty': item_ledgers[item.pk]['wastage_qty'],
                'closing_qty': item_ledgers[item.pk]['closing_qty'],
                'closing_value': item_ledgers[item.pk]['closing_qty'] * item.purchase_price,
                'current_stock': item.current_stock,
                'purchase_price': item.purchase_price,
                'selling_price': item.selling_price,
                'purchase_total': item_ledgers[item.pk]['purchase_value'],
                'sales_qty': sales_by_item_id[item.pk]['qty'],
                'sales_total': sales_by_item_id[item.pk]['revenue'],
            }
            for item in items
        ),
        key=lambda row: (row['category_label'], row['item'].name),
    )

    opening_value = sum(item_ledgers[i.pk]['opening_qty'] * i.purchase_price for i in items)
    closing_value = sum(item_ledgers[i.pk]['closing_qty'] * i.purchase_price for i in items)
    purchase_value_total = sum(item_ledgers[i.pk]['purchase_value'] for i in items)
    wastage_value_total = sum(item_ledgers[i.pk]['wastage_value'] for i in items)
    sales_revenue_total = sum(line.total_price for line in sale_items)
    cogs_total = sum(item_ledgers[i.pk]['sold_qty'] * i.purchase_price for i in items)

    active_items = [i for i in items if i.is_active]
    low_stock_items = [i for i in active_items if i.current_stock <= i.low_stock_threshold]

    return {
        'date_from': date_from,
        'date_to': date_to,
        'items': items,
        'item_detail_rows': item_detail_rows,
        'category_summary': sorted(category_summary.items()),
        'purchase_register': sorted(purchase_register, key=lambda r: r['value'], reverse=True),
        'wastage_register': sorted(wastage_register, key=lambda r: r['value'], reverse=True),
        'sales_by_product': sorted(sales_by_product.items(), key=lambda r: r[1]['revenue'], reverse=True),
        'sale_items': sale_items,
        'kpis': {
            'opening_value': opening_value,
            'closing_value': closing_value,
            'purchase_value': purchase_value_total,
            'wastage_value': wastage_value_total,
            'sales_revenue': sales_revenue_total,
            'cogs': cogs_total,
            'gross_profit': sales_revenue_total - cogs_total,
        },
        'total_items': len(active_items),
        'low_stock_items': low_stock_items,
        'low_stock_count': len(low_stock_items),
        'out_of_stock_count': len([i for i in active_items if i.current_stock <= 0]),
    }


@role_required(*REPORT_ROLES)
def inventory_report(request):
    data = _inventory_period_rows(request)
    data['presets'] = _date_range_presets(timezone.localdate())
    return render(request, 'reports/inventory.html', data)


@role_required(*REPORT_ROLES)
def inventory_export_pdf(request):
    data = _inventory_period_rows(request)
    kpis = data['kpis']
    subtitle = f"{data['date_from']} to {data['date_to']}"

    sections = [
        {
            'heading': 'Item Stock Detail (every item, every category)',
            'headers': ['Item', 'Category', 'Opening', 'Stock In', 'Sold', 'Wastage', 'Closing', 'Current Stock'],
            'rows': [
                [r['item'].name, r['category_label'], r['opening_qty'], r['stock_in_qty'], r['sold_qty'],
                 r['wastage_qty'], r['closing_qty'], r['current_stock']]
                for r in data['item_detail_rows']
            ],
        },
        {
            'heading': 'Stock Movement by Category',
            'headers': ['Category', 'Opening', 'Stock In', 'Sold', 'Wastage', 'Closing'],
            'rows': [
                [dict(InventoryItem.Category.choices).get(cat, cat), row['opening_qty'], row['stock_in_qty'],
                 row['sold_qty'], row['wastage_qty'], row['closing_qty']]
                for cat, row in data['category_summary']
            ],
        },
        {
            'heading': 'Sales Register (by product)',
            'headers': ['Product', 'Category', 'Qty Sold', 'Revenue'],
            'rows': [[name, r['category'], r['qty'], f"₹{r['revenue']}"] for name, r in data['sales_by_product']],
            'totals_row': ['Total', '', '', f"₹{kpis['sales_revenue']}"],
        },
        {
            'heading': 'Purchase Register (stock in)',
            'headers': ['Product', 'Supplier', 'Qty In', 'Value'],
            'rows': [[r['item'].name, r['supplier'], r['qty'], f"₹{r['value']}"] for r in data['purchase_register']],
            'totals_row': ['Total', '', '', f"₹{kpis['purchase_value']}"],
        },
        {
            'heading': 'Wastage (damaged / expired)',
            'headers': ['Product', 'Qty', 'Value'],
            'rows': [[r['item'].name, r['qty'], f"₹{r['value']}"] for r in data['wastage_register']],
            'totals_row': ['Total', '', f"₹{kpis['wastage_value']}"],
        },
        {
            'heading': 'Low Stock (current)',
            'headers': ['Product', 'Stock', 'Threshold'],
            'rows': [[i.name, i.current_stock, i.low_stock_threshold] for i in data['low_stock_items']],
        },
        {
            'heading': 'Summary',
            'headers': ['Metric', 'Amount'],
            'rows': [
                ['Opening stock value', f"₹{kpis['opening_value']}"],
                ['Purchases (stock in)', f"₹{kpis['purchase_value']}"],
                ['Sales revenue', f"₹{kpis['sales_revenue']}"],
                ['Cost of goods sold (at current cost)', f"₹{kpis['cogs']}"],
                ['Wastage', f"₹{kpis['wastage_value']}"],
                ['Closing stock value', f"₹{kpis['closing_value']}"],
                ['Gross profit', f"₹{kpis['gross_profit']}"],
            ],
        },
    ]
    return render_multi_table_pdf(
        title='Inventory & Sales Report',
        subtitle=subtitle,
        sections=sections,
        filename=f"inventory_{data['date_from']}_to_{data['date_to']}.pdf",
    )


@role_required(*REPORT_ROLES)
def inventory_export_excel(request):
    data = _inventory_period_rows(request)
    kpis = data['kpis']
    subtitle = f"{data['date_from']} to {data['date_to']}"

    sheets = [
        {
            # First tab, so it's what actually opens when the file is
            # double-clicked — the item-level detail is the primary ask,
            # not the totals.
            'name': 'Item Stock Detail',
            'subtitle': f'Every item, every category — {subtitle}',
            'headers': [
                'Item', 'Category', 'Opening Qty', 'Stock In Qty', 'Sold Qty', 'Wastage Qty',
                'Closing Qty (as of To date)', 'Current Stock (live)',
                'Purchase Price (₹)', 'Selling Price (₹)',
                'Purchase Total (₹)', 'Sales Total (₹)', 'Closing Stock Value (₹)',
            ],
            'rows': [
                [
                    r['item'].name, r['category_label'], r['opening_qty'], r['stock_in_qty'], r['sold_qty'],
                    r['wastage_qty'], r['closing_qty'], r['current_stock'],
                    r['purchase_price'], r['selling_price'],
                    r['purchase_total'], r['sales_total'], r['closing_value'],
                ]
                for r in data['item_detail_rows']
            ],
        },
        {
            'name': 'Summary',
            'subtitle': subtitle,
            'headers': ['Metric', 'Amount (₹)'],
            'rows': [
                ['Opening stock value', kpis['opening_value']],
                ['Purchases (stock in)', kpis['purchase_value']],
                ['Sales revenue', kpis['sales_revenue']],
                ['Cost of goods sold (at current purchase price)', kpis['cogs']],
                ['Wastage (damaged / expired)', kpis['wastage_value']],
                ['Closing stock value', kpis['closing_value']],
                ['Gross profit', kpis['gross_profit']],
            ],
        },
        {
            'name': 'Stock Movement by Category',
            'subtitle': subtitle,
            'headers': ['Category', 'Opening Qty', 'Stock In Qty', 'Sold Qty', 'Wastage Qty', 'Closing Qty'],
            'rows': [
                [dict(InventoryItem.Category.choices).get(cat, cat), row['opening_qty'], row['stock_in_qty'],
                 row['sold_qty'], row['wastage_qty'], row['closing_qty']]
                for cat, row in data['category_summary']
            ],
        },
        {
            'name': 'Sales Register',
            'subtitle': subtitle,
            'headers': ['Bill No', 'Date', 'Guest', 'Product', 'Qty', 'Unit Price', 'Total'],
            'rows': [
                [
                    line.purchase.bill_number,
                    timezone.localtime(line.purchase.created_at).strftime('%Y-%m-%d %H:%M'),
                    line.purchase.guest.name if line.purchase.guest else 'Walk-in',
                    line.product.name,
                    line.quantity,
                    line.unit_price,
                    line.total_price,
                ]
                for line in data['sale_items']
            ],
            'totals_row': ['', '', '', '', '', 'Total', kpis['sales_revenue']],
        },
        {
            'name': 'Purchase Register',
            'subtitle': subtitle,
            'headers': ['Product', 'Category', 'Supplier', 'Qty In', 'Value (₹)'],
            'rows': [
                [r['item'].name, r['item'].get_category_display(), r['supplier'], r['qty'], r['value']]
                for r in data['purchase_register']
            ],
            'totals_row': ['', '', '', 'Total', kpis['purchase_value']],
        },
        {
            'name': 'Wastage',
            'subtitle': subtitle,
            'headers': ['Product', 'Category', 'Qty', 'Value (₹)'],
            'rows': [
                [r['item'].name, r['item'].get_category_display(), r['qty'], r['value']]
                for r in data['wastage_register']
            ],
            'totals_row': ['', '', 'Total', kpis['wastage_value']],
        },
        {
            'name': 'Low Stock (current)',
            'headers': ['Product', 'Category', 'Current Stock', 'Reorder Threshold', 'Supplier'],
            'rows': [
                [i.name, i.get_category_display(), i.current_stock, i.low_stock_threshold, i.supplier.name if i.supplier else '—']
                for i in data['low_stock_items']
            ],
        },
    ]
    return render_workbook_xlsx(
        filename=f"inventory_{data['date_from']}_to_{data['date_to']}.xlsx",
        sheets=sheets,
        workbook_title='Dormer Community — Inventory & Sales Report',
        workbook_subtitle=subtitle,
    )


def _guest_rows(request):
    date_from, date_to = _date_range(request)
    stays = scope_queryset(request, GuestStay.objects.select_related('guest', 'property').filter(
        check_in_date__gte=date_from, check_in_date__lte=date_to,
    ))
    by_source = stays.values('booking_source').annotate(total=Count('id')).order_by('-total')
    by_nationality = stays.exclude(guest__nationality='').values('guest__nationality').annotate(total=Count('id')).order_by('-total')[:15]
    return date_from, date_to, stays, by_source, by_nationality


@role_required(*REPORT_ROLES)
def guests_report(request):
    date_from, date_to, stays, by_source, by_nationality = _guest_rows(request)
    return render(request, 'reports/guests.html', {
        'date_from': date_from,
        'date_to': date_to,
        'total_arrivals': stays.count(),
        'by_source': by_source,
        'by_nationality': by_nationality,
    })


@role_required(*REPORT_ROLES)
def guests_export(request):
    date_from, date_to, stays, by_source, by_nationality = _guest_rows(request)
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="guests_{date_from}_to_{date_to}.csv"'
    writer = csv.writer(response)
    writer.writerow(['guest_name', 'mobile', 'nationality', 'check_in_date', 'checkout_date', 'booking_source', 'status'])
    for stay in stays.select_related('guest'):
        writer.writerow([
            stay.guest.name if stay.guest else '',
            stay.guest.mobile_number if stay.guest else '',
            stay.guest.nationality if stay.guest else '',
            stay.check_in_date,
            stay.checkout_date,
            stay.booking_source_label,
            stay.get_status_display(),
        ])
    return response


@role_required(*REPORT_ROLES)
def guests_export_pdf(request):
    date_from, date_to, stays, by_source, by_nationality = _guest_rows(request)
    rows = [[row['booking_source'] or 'Unknown', row['total']] for row in by_source]
    rows.append(['— By nationality —', ''])
    rows += [[row['guest__nationality'], row['total']] for row in by_nationality]
    return render_table_pdf(
        title='Guest Operations Report',
        subtitle=f'{date_from} to {date_to}',
        headers=['Segment', 'Count'],
        rows=rows,
        totals_row=['Total arrivals', stays.count()],
        filename=f'guests_{date_from}_to_{date_to}.pdf',
    )


@role_required(*REPORT_ROLES)
def operations_report(request):
    date_from, date_to = _date_range(request, default_days=7)
    notes = scope_queryset(request, GuestStayNote.objects.select_related('stay', 'stay__guest', 'created_by').filter(
        created_at__date__gte=date_from, created_at__date__lte=date_to,
    ), field='stay__property')
    beds = scope_queryset(request, Bed.objects.select_related('room', 'room__property'), field='room__property')
    return render(request, 'reports/operations.html', {
        'date_from': date_from,
        'date_to': date_to,
        'notes': notes[:100],
        'maintenance_beds_count': beds.filter(status=Bed.Status.MAINTENANCE).count(),
        'cleaning_beds_count': beds.filter(status=Bed.Status.CLEANING).count(),
        'note_type_choices': GuestStayNote.NoteType.choices,
    })


@role_required(*REPORT_ROLES)
def operations_export(request):
    date_from, date_to = _date_range(request, default_days=7)
    notes = scope_queryset(request, GuestStayNote.objects.select_related('stay', 'stay__guest', 'created_by').filter(
        created_at__date__gte=date_from, created_at__date__lte=date_to,
    ), field='stay__property')
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="operations_{date_from}_to_{date_to}.csv"'
    writer = csv.writer(response)
    writer.writerow(['date', 'type', 'guest', 'note', 'staff'])
    for note in notes:
        writer.writerow([
            note.created_at.strftime('%Y-%m-%d %H:%M'),
            note.get_note_type_display(),
            note.stay.guest.name if note.stay and note.stay.guest else '',
            note.body,
            note.created_by.get_username() if note.created_by else '',
        ])
    return response


@role_required(*REPORT_ROLES)
def operations_export_pdf(request):
    date_from, date_to = _date_range(request, default_days=7)
    notes = scope_queryset(request, GuestStayNote.objects.select_related('stay', 'stay__guest', 'created_by').filter(
        created_at__date__gte=date_from, created_at__date__lte=date_to,
    ), field='stay__property')
    rows = [
        [note.created_at.strftime('%Y-%m-%d %H:%M'), note.get_note_type_display(), note.stay.guest.name if note.stay and note.stay.guest else '']
        for note in notes[:200]
    ]
    return render_table_pdf(
        title='Operations Report',
        subtitle=f'{date_from} to {date_to}',
        headers=['Date', 'Type', 'Guest'],
        rows=rows,
        totals_row=['Total notes', str(notes.count())],
        filename=f'operations_{date_from}_to_{date_to}.pdf',
    )
