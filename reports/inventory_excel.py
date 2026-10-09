"""Inventory & Sales Excel export, laid out for an accountant.

Three questions per item, answered left-to-right on one row:
  how much did we have (opening), what came in/went out (purchased/sold/
  wastage), and how much is left (closing) — then what that sale was
  worth (sales, cost, gross profit). Items are grouped by category with a
  subtotal under each and a grand total at the bottom.

Sheets:
  1. Stock Statement — the per-item opening → closing statement
  2. Summary         — stock reconciliation, profit & loss, category table
  3. Daily Sales     — one row per day, for daily/weekly/monthly checks
  4. Sales Register  — every bill line in the period
"""

from collections import defaultdict
from datetime import date as date_cls
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone

from inventory.models import GuestPurchase

NAVY = '16215C'
HEADER_FILL = 'E8EAF6'
SUBTOTAL_FILL = 'F3F4F6'
GRAND_FILL = 'DDE3F5'
MUTED = '6B7280'
GREEN = '15803D'
RED = 'B91C1C'

QTY_FMT = '#,##0;-#,##0;0'
MONEY_FMT = '#,##0.00;[Red]-#,##0.00;0.00'
PCT_FMT = '0.0%'


def _pct(part, whole):
    return float(part) / float(whole) if whole else 0


def _nice_date(value):
    return date_cls.fromisoformat(str(value)).strftime('%d %b %Y')


class _Sheet:
    """Small helper around an openpyxl worksheet that tracks the write
    cursor and applies the shared styles."""

    def __init__(self, wb, name, title, subtitle):
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

        self.Font, self.PatternFill, self.Alignment = Font, PatternFill, Alignment
        self.ws = wb.create_sheet(title=name[:31])
        self.row = 1
        self.thin = Border(bottom=Side(style='thin', color='D1D5DB'))
        self.double = Border(top=Side(style='thin', color=NAVY), bottom=Side(style='double', color=NAVY))
        self.ws.sheet_view.showGridLines = False
        self.write_row([title], font=Font(bold=True, size=14, color=NAVY))
        self.write_row([subtitle], font=Font(size=10, color=MUTED))
        self.row += 1

    def fill(self, color):
        return self.PatternFill(start_color=color, end_color=color, fill_type='solid')

    def write_row(self, values, font=None, fill=None, formats=None, border=None, start_col=1):
        formats = formats or {}
        for offset, value in enumerate(values):
            col = start_col + offset
            cell = self.ws.cell(row=self.row, column=col, value=value)
            if font:
                cell.font = font
            if fill:
                cell.fill = fill
            if border:
                cell.border = border
            if offset in formats and value is not None and not isinstance(value, str):
                cell.number_format = formats[offset]
        self.row += 1
        return self.row - 1

    def header(self, headers, start_col=1):
        row = self.write_row(
            headers, font=self.Font(bold=True, color=NAVY), fill=self.fill(HEADER_FILL), start_col=start_col,
        )
        for offset in range(len(headers)):
            self.ws.cell(row=row, column=start_col + offset).alignment = self.Alignment(
                horizontal='center' if offset else 'left', vertical='center', wrap_text=True,
            )
        self.ws.row_dimensions[row].height = 32
        return row

    def section(self, text):
        self.row += 1
        self.write_row([text], font=self.Font(bold=True, size=11, color=NAVY))

    def widths(self, widths):
        from openpyxl.utils import get_column_letter

        for index, width in enumerate(widths, start=1):
            self.ws.column_dimensions[get_column_letter(index)].width = width


# Stock Statement columns: (header, row-dict key, number format, sum it in totals?)
STATEMENT_COLUMNS = [
    ('S.No', 'sno', None, False),
    ('Item', 'name', None, False),
    ('Category', 'category', None, False),
    ('Opening Stock', 'opening_qty', QTY_FMT, True),
    ('Purchased', 'stock_in_qty', QTY_FMT, True),
    ('Sold', 'sold_qty', QTY_FMT, True),
    ('Internal Use', 'used_qty', QTY_FMT, True),
    ('Wastage', 'wastage_qty', QTY_FMT, True),
    ('Adjustment (+/−)', 'adjustment_qty', QTY_FMT, True),
    ('Closing Stock', 'closing_qty', QTY_FMT, True),
    ('Sold?', 'sold_flag', None, False),
    ('% Sold', 'pct_sold', PCT_FMT, False),
    ('Cost Price (₹)', 'purchase_price', MONEY_FMT, False),
    ('Selling Price (₹)', 'selling_price', MONEY_FMT, False),
    ('Purchase Amount (₹)', 'purchase_total', MONEY_FMT, True),
    ('Sales Amount (₹)', 'sales_total', MONEY_FMT, True),
    ('Cost of Goods Sold (₹)', 'cogs', MONEY_FMT, True),
    ('Gross Profit (₹)', 'gross_profit', MONEY_FMT, True),
    ('Closing Stock Value (₹)', 'closing_value', MONEY_FMT, True),
]
SUM_KEYS = [key for _, key, _, summed in STATEMENT_COLUMNS if summed]
# Columns that only appear when at least one item has a non-zero value,
# so a normal month's sheet stays narrow.
OPTIONAL_KEYS = ('used_qty', 'adjustment_qty')


def _statement_rows(item_detail_rows, all_sale_items):
    sales_by_item = defaultdict(lambda: 0)
    for line in all_sale_items:
        sales_by_item[line.product_id] += line.total_price

    rows = []
    for r in item_detail_rows:
        item = r['item']
        # The ledger's "sold" also counts manual stock-outs (internal use);
        # split those out so only guest sales carry a cost against revenue.
        used_qty = r.get('used_qty', 0)
        sold_qty = r['sold_qty'] - used_qty
        expected = r['opening_qty'] + r['stock_in_qty'] - sold_qty - used_qty - r['wastage_qty']
        sales_total = sales_by_item[item.pk]
        cogs = sold_qty * item.purchase_price
        rows.append({
            'name': item.name,
            'category': r['category_label'],
            'opening_qty': r['opening_qty'],
            'stock_in_qty': r['stock_in_qty'],
            'sold_qty': sold_qty,
            'used_qty': used_qty,
            'used_value': used_qty * item.purchase_price,
            'wastage_qty': r['wastage_qty'],
            'adjustment_qty': r['closing_qty'] - expected,
            'closing_qty': r['closing_qty'],
            'purchase_price': item.purchase_price,
            'selling_price': item.selling_price,
            'purchase_total': r['purchase_total'],
            'sales_total': sales_total,
            'cogs': cogs,
            'gross_profit': sales_total - cogs,
            'closing_value': r['closing_value'],
            'no_cost': not item.purchase_price and sold_qty > 0,
        })
    return rows


def _totals(rows):
    totals = {key: sum(row[key] for row in rows) for key in SUM_KEYS + ['used_value']}
    totals['pct_sold'] = _pct(totals['sold_qty'], totals['opening_qty'] + totals['stock_in_qty'])
    return totals


def _write_statement(wb, rows, period):
    from openpyxl.formatting.rule import CellIsRule

    sheet = _Sheet(wb, 'Stock Statement', 'Stock Statement — Opening to Closing', period)
    shown = {key for key in OPTIONAL_KEYS if any(row[key] for row in rows)}
    columns = [c for c in STATEMENT_COLUMNS if c[1] not in OPTIONAL_KEYS or c[1] in shown]
    formats = {index: fmt for index, (_, _, fmt, _) in enumerate(columns) if fmt}
    header_row = sheet.header([c[0] for c in columns])

    by_category = defaultdict(list)
    for row in rows:
        by_category[row['category']].append(row)

    sno = 0
    for category in sorted(by_category):
        cat_rows = by_category[category]
        for row in cat_rows:
            sno += 1
            available = row['opening_qty'] + row['stock_in_qty']
            values = dict(row, sno=sno, pct_sold=_pct(row['sold_qty'], available),
                          sold_flag='Yes' if row['sold_qty'] else 'Not sold')
            sheet.write_row([values[c[1]] for c in columns], formats=formats, border=sheet.thin)
        subtotal = dict(_totals(cat_rows), sno=None, name=f'{category} — Total', category=None,
                        sold_flag=None, purchase_price=None, selling_price=None)
        sheet.write_row([subtotal[c[1]] for c in columns], formats=formats,
                        font=sheet.Font(bold=True), fill=sheet.fill(SUBTOTAL_FILL))

    grand = dict(_totals(rows), sno=None, name='GRAND TOTAL', category=None,
                 sold_flag=None, purchase_price=None, selling_price=None)
    sheet.write_row([grand[c[1]] for c in columns], formats=formats,
                    font=sheet.Font(bold=True, size=11, color=NAVY), fill=sheet.fill(GRAND_FILL), border=sheet.double)

    # "Not sold" in red so idle stock stands out at a glance.
    from openpyxl.utils import get_column_letter
    flag_col = get_column_letter([c[1] for c in columns].index('sold_flag') + 1)
    sheet.ws.conditional_formatting.add(
        f'{flag_col}{header_row + 1}:{flag_col}{sheet.row}',
        CellIsRule(operator='equal', formula=['"Not sold"'], font=sheet.Font(color=RED, bold=True)),
    )

    width_by_key = {'sno': 6, 'name': 30, 'category': 16, 'sold_flag': 10, 'pct_sold': 9}
    sheet.widths([width_by_key.get(c[1], 13) for c in columns])
    sheet.ws.freeze_panes = sheet.ws.cell(row=header_row + 1, column=3)
    sheet.ws.auto_filter.ref = f'A{header_row}:{get_column_letter(len(columns))}{header_row}'
    return shown


def _write_summary(wb, rows, sale_items, kpis, period, shown):
    sheet = _Sheet(wb, 'Summary', 'Inventory & Sales Summary', period)
    bold = sheet.Font(bold=True)
    grand = _totals(rows)
    sales = sum(line.total_price for line in sale_items)
    collected = sum(line.total_price for line in sale_items if line.purchase.payment_status == GuestPurchase.PaymentStatus.COLLECTED)
    cogs = grand['cogs']
    gross_profit = sales - cogs
    available = grand['opening_qty'] + grand['stock_in_qty']

    sheet.section('1. Stock (quantity)')
    stock_lines = [
        ('Opening stock', grand['opening_qty']),
        ('Add: Purchased', grand['stock_in_qty']),
        ('Total available', available),
        ('Less: Sold', grand['sold_qty']),
    ]
    if 'used_qty' in shown:
        stock_lines.append(('Less: Internal use', grand['used_qty']))
    stock_lines.append(('Less: Wastage (damaged / expired)', grand['wastage_qty']))
    if 'adjustment_qty' in shown:
        stock_lines.append(('Add/Less: Stock count adjustment', grand['adjustment_qty']))
    for label, value in stock_lines:
        sheet.write_row([label, value], formats={1: QTY_FMT}, border=sheet.thin,
                        font=bold if label == 'Total available' else None)
    sheet.write_row(['Closing stock', grand['closing_qty']], formats={1: QTY_FMT},
                    font=sheet.Font(bold=True, color=NAVY), border=sheet.double)
    sheet.write_row(['% of available stock sold', _pct(grand['sold_qty'], available)], formats={1: PCT_FMT}, font=bold)
    sold_items = sum(1 for row in rows if row['sold_qty'])
    sheet.write_row(['Items sold (at least one unit)', f'{sold_items} of {len(rows)}'])
    sheet.write_row(['Items not sold at all', len(rows) - sold_items])

    sheet.section('2. Profit (₹)')
    sheet.write_row(['Sales', sales], formats={1: MONEY_FMT}, border=sheet.thin, font=bold)
    sheet.write_row(['      of which collected', collected], formats={1: MONEY_FMT}, font=sheet.Font(color=MUTED))
    sheet.write_row(['      of which pending (unpaid)', sales - collected], formats={1: MONEY_FMT},
                    font=sheet.Font(color=MUTED), border=sheet.thin)
    sheet.write_row(['Less: Cost of goods sold', cogs], formats={1: MONEY_FMT}, border=sheet.thin)
    sheet.write_row(['Gross profit', gross_profit], formats={1: MONEY_FMT},
                    font=sheet.Font(bold=True, color=GREEN if gross_profit >= 0 else RED), border=sheet.double)
    sheet.write_row(['Gross profit margin (on sales)', _pct(gross_profit, sales)], formats={1: PCT_FMT}, font=bold)

    sheet.section('3. Stock value (₹, at cost price)')
    value_lines = [('Opening stock value', kpis['opening_value']), ('Add: Purchases', kpis['purchase_value'])]
    if 'used_qty' in shown:
        value_lines.append(('Internal use (at cost)', grand['used_value']))
    value_lines.append(('Wastage (at cost)', kpis['wastage_value']))
    for label, value in value_lines:
        sheet.write_row([label, value], formats={1: MONEY_FMT}, border=sheet.thin)
    sheet.write_row(['Closing stock value', kpis['closing_value']], formats={1: MONEY_FMT},
                    font=sheet.Font(bold=True, color=NAVY), border=sheet.double)

    sheet.section('4. Category-wise')
    headers = ['Category', 'Opening', 'Purchased', 'Available', 'Sold', '% Sold', 'Closing',
               'Sales (₹)', 'Cost of Goods Sold (₹)', 'Gross Profit (₹)', 'Margin %', 'Share of Sales']
    formats = {1: QTY_FMT, 2: QTY_FMT, 3: QTY_FMT, 4: QTY_FMT, 5: PCT_FMT, 6: QTY_FMT,
               7: MONEY_FMT, 8: MONEY_FMT, 9: MONEY_FMT, 10: PCT_FMT, 11: PCT_FMT}
    sheet.header(headers)
    by_category = defaultdict(list)
    for row in rows:
        by_category[row['category']].append(row)
    row_sales_total = grand['sales_total']

    def category_line(label, t):
        avail = t['opening_qty'] + t['stock_in_qty']
        profit = t['sales_total'] - t['cogs']
        return [label, t['opening_qty'], t['stock_in_qty'], avail, t['sold_qty'], _pct(t['sold_qty'], avail),
                t['closing_qty'], t['sales_total'], t['cogs'], profit, _pct(profit, t['sales_total']),
                _pct(t['sales_total'], row_sales_total)]

    for category in sorted(by_category):
        sheet.write_row(category_line(category, _totals(by_category[category])), formats=formats, border=sheet.thin)
    sheet.write_row(category_line('GRAND TOTAL', grand), formats=formats,
                    font=sheet.Font(bold=True, color=NAVY), fill=sheet.fill(GRAND_FILL), border=sheet.double)

    notes = []
    no_cost = [row['name'] for row in rows if row['no_cost']]
    if no_cost:
        notes.append(
            f'{len(no_cost)} sold item(s) have no cost price set, so their full sale counts as profit: '
            + ', '.join(no_cost)
        )
    notes.append('Sales include every bill in the period, paid or pending; the split is shown above.')
    notes.append('Cost of goods sold = units sold × each item\'s current cost price.')
    sheet.section('Notes')
    for note in notes:
        sheet.write_row([f'• {note}'], font=sheet.Font(size=9, color=MUTED))

    sheet.widths([34, 14, 12, 12, 10, 10, 10, 14, 16, 14, 10, 12])


def _write_daily_sales(wb, sale_items, period):
    sheet = _Sheet(wb, 'Daily Sales', 'Daily Sales', period)
    days = defaultdict(lambda: {'bills': set(), 'qty': 0, 'amount': 0, 'collected': 0})
    for line in sale_items:
        day = days[timezone.localtime(line.purchase.created_at).date()]
        day['bills'].add(line.purchase_id)
        day['qty'] += line.quantity
        day['amount'] += line.total_price
        if line.purchase.payment_status == GuestPurchase.PaymentStatus.COLLECTED:
            day['collected'] += line.total_price
    header_row = sheet.header(['Date', 'Day', 'Bills', 'Units Sold', 'Sales (₹)', 'Collected (₹)', 'Pending (₹)'])
    formats = {2: QTY_FMT, 3: QTY_FMT, 4: MONEY_FMT, 5: MONEY_FMT, 6: MONEY_FMT}
    for day in sorted(days):
        d = days[day]
        sheet.write_row([day.strftime('%d %b %Y'), day.strftime('%A'), len(d['bills']), d['qty'], d['amount'],
                         d['collected'], d['amount'] - d['collected']], formats=formats, border=sheet.thin)
    total = lambda key: sum(d[key] for d in days.values())
    sheet.write_row(
        ['TOTAL', f'{len(days)} day(s)', sum(len(d['bills']) for d in days.values()), total('qty'),
         total('amount'), total('collected'), total('amount') - total('collected')],
        formats=formats, font=sheet.Font(bold=True, color=NAVY), fill=sheet.fill(GRAND_FILL), border=sheet.double,
    )
    sheet.widths([14, 12, 8, 12, 14, 14, 14])
    sheet.ws.freeze_panes = sheet.ws.cell(row=header_row + 1, column=1)


def _write_sales_register(wb, sale_items, period):
    sheet = _Sheet(wb, 'Sales Register', 'Sales Register — every bill line', period)
    header_row = sheet.header(['Date', 'Bill No', 'Guest', 'Item', 'Category', 'Qty', 'Rate (₹)', 'Amount (₹)', 'Payment'])
    formats = {5: QTY_FMT, 6: MONEY_FMT, 7: MONEY_FMT}
    for line in sorted(sale_items, key=lambda l: l.purchase.created_at):
        sheet.write_row([
            timezone.localtime(line.purchase.created_at).strftime('%d %b %Y %H:%M'),
            line.purchase.bill_number,
            line.purchase.guest.name if line.purchase.guest else 'Walk-in',
            line.product.name,
            line.product.get_category_display(),
            line.quantity,
            line.unit_price,
            line.total_price,
            line.purchase.get_payment_status_display(),
        ], formats=formats, border=sheet.thin)
    sheet.write_row(['TOTAL', None, None, None, None, sum(l.quantity for l in sale_items), None,
                     sum(l.total_price for l in sale_items)],
                    formats=formats, font=sheet.Font(bold=True, color=NAVY), fill=sheet.fill(GRAND_FILL),
                    border=sheet.double)
    sheet.widths([18, 30, 20, 30, 16, 8, 10, 12, 11])
    sheet.ws.freeze_panes = sheet.ws.cell(row=header_row + 1, column=1)


def render_inventory_xlsx(data, filename):
    from openpyxl import Workbook

    date_from = date_cls.fromisoformat(str(data['date_from']))
    date_to = date_cls.fromisoformat(str(data['date_to']))
    days = (date_to - date_from).days + 1
    period = (
        f'Period: {_nice_date(date_from)} to {_nice_date(date_to)} ({days} day{"s" if days != 1 else ""})'
        f'  ·  Generated {timezone.localtime().strftime("%d %b %Y %H:%M")}'
    )

    sale_items = data['all_sale_items']
    rows = _statement_rows(data['item_detail_rows'], sale_items)
    wb = Workbook()
    wb.remove(wb.active)
    shown = _write_statement(wb, rows, period)
    _write_summary(wb, rows, sale_items, data['kpis'], period, shown)
    _write_daily_sales(wb, sale_items, period)
    _write_sales_register(wb, sale_items, period)
    for ws in wb.worksheets:
        ws.page_setup.orientation = 'landscape'
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    wb.active = 0

    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
