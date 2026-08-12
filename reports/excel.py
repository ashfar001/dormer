"""Generic multi-sheet .xlsx builder shared by report exports.

Mirrors `reports.pdf.render_table_pdf` — parameterized so any report can
hand it a list of sheets and get back a real Excel workbook (typed
number cells, one tab per section) rather than a CSV renamed to .xlsx.
"""

from io import BytesIO

from django.http import HttpResponse

HEADER_FILL = 'F1F2F7'
HEADER_FONT_COLOR = '16215C'
TITLE_FONT_COLOR = '16215C'


def render_workbook_xlsx(filename, sheets, workbook_title=None, workbook_subtitle=None):
    """Build and return an .xlsx `HttpResponse`.

    ``sheets`` is a list of dicts, each with:
      - ``name``: sheet tab name (Excel caps this at 31 chars)
      - ``headers``: column header strings
      - ``rows``: list of row tuples/lists (numbers stay numbers, not strings)
      - ``totals_row``: optional trailing bold row
      - ``subtitle``: optional per-sheet caption under the header row
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)

    header_fill = PatternFill(start_color=HEADER_FILL, end_color=HEADER_FILL, fill_type='solid')
    header_font = Font(bold=True, color=HEADER_FONT_COLOR)
    title_font = Font(bold=True, size=13, color=TITLE_FONT_COLOR)
    subtitle_font = Font(italic=True, size=9, color='6B7280')
    totals_font = Font(bold=True)

    for sheet in sheets:
        ws = wb.create_sheet(title=sheet['name'][:31])
        headers = sheet['headers']
        row_cursor = 1

        if workbook_title:
            ws.cell(row=row_cursor, column=1, value=workbook_title).font = title_font
            row_cursor += 1
        caption = sheet.get('subtitle') or workbook_subtitle
        if caption:
            ws.cell(row=row_cursor, column=1, value=caption).font = subtitle_font
            row_cursor += 1
        if workbook_title or caption:
            row_cursor += 1

        for col, header in enumerate(headers, start=1):
            cell = ws.cell(row=row_cursor, column=col, value=header)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal='left')
        header_row = row_cursor
        row_cursor += 1

        for row in sheet['rows']:
            for col, value in enumerate(row, start=1):
                ws.cell(row=row_cursor, column=col, value=value)
            row_cursor += 1

        totals_row = sheet.get('totals_row')
        if totals_row:
            for col, value in enumerate(totals_row, start=1):
                cell = ws.cell(row=row_cursor, column=col, value=value)
                cell.font = totals_font
            row_cursor += 1

        ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
        for col in range(1, len(headers) + 1):
            longest = len(str(headers[col - 1]))
            for row in sheet['rows']:
                if col - 1 < len(row):
                    longest = max(longest, len(str(row[col - 1])))
            ws.column_dimensions[get_column_letter(col)].width = min(max(longest + 2, 10), 42)

    wb.active = 0  # always open on the first sheet, not whichever was last edited
    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    response = HttpResponse(
        buffer.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
