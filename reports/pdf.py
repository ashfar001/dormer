"""Small generic tabular PDF renderer shared by report exports.

Mirrors the reportlab pattern already used for the guest invoice — same
library, same simple canvas-drawing approach, just parameterized for an
arbitrary table instead of a fixed invoice layout.
"""

from io import BytesIO

from django.http import FileResponse


def render_table_pdf(title, subtitle, headers, rows, filename, totals_row=None):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    col_width = (width - 100) / len(headers)

    def new_page():
        y = height - 50
        p.setFont('Helvetica-Bold', 18)
        p.drawString(50, y, 'Dormer Community')
        y -= 20
        p.setFont('Helvetica', 11)
        p.drawString(50, y, title)
        if subtitle:
            y -= 14
            p.setFont('Helvetica', 9)
            p.drawString(50, y, subtitle)
        y -= 20
        p.line(50, y, width - 50, y)
        y -= 20
        p.setFont('Helvetica-Bold', 9)
        for i, header in enumerate(headers):
            p.drawString(50 + i * col_width, y, str(header))
        y -= 8
        p.line(50, y, width - 50, y)
        y -= 16
        p.setFont('Helvetica', 9)
        return y

    y = new_page()
    for row in rows:
        if y < 70:
            p.showPage()
            y = new_page()
        for i, cell in enumerate(row):
            p.drawString(50 + i * col_width, y, str(cell))
        y -= 16

    if totals_row:
        y -= 8
        p.line(50, y, width - 50, y)
        y -= 16
        p.setFont('Helvetica-Bold', 9)
        for i, cell in enumerate(totals_row):
            p.drawString(50 + i * col_width, y, str(cell))

    p.showPage()
    p.save()
    buffer.seek(0)
    return FileResponse(buffer, as_attachment=False, filename=filename)


def render_multi_table_pdf(title, subtitle, sections, filename):
    """Same visual language as `render_table_pdf`, but for a report made of
    several distinct tables (e.g. Stock Movement, Sales Register, Purchase
    Register) stacked on one document instead of a single flat table.

    ``sections`` is a list of dicts: ``{'heading', 'headers', 'rows',
    'totals_row'}``. Each section starts on a fresh page.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    p = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4

    def new_page(heading, headers):
        col_width = (width - 100) / len(headers)
        y = height - 50
        p.setFont('Helvetica-Bold', 18)
        p.drawString(50, y, 'Dormer Community')
        y -= 20
        p.setFont('Helvetica', 11)
        p.drawString(50, y, title)
        if subtitle:
            y -= 14
            p.setFont('Helvetica', 9)
            p.drawString(50, y, subtitle)
        y -= 22
        p.setFont('Helvetica-Bold', 13)
        p.drawString(50, y, heading)
        y -= 16
        p.line(50, y, width - 50, y)
        y -= 20
        p.setFont('Helvetica-Bold', 9)
        for i, header in enumerate(headers):
            p.drawString(50 + i * col_width, y, str(header))
        y -= 8
        p.line(50, y, width - 50, y)
        y -= 16
        p.setFont('Helvetica', 9)
        return y, col_width

    first_section = True
    for section in sections:
        headers = section['headers']
        heading = section['heading']
        if not first_section:
            p.showPage()
        first_section = False
        y, col_width = new_page(heading, headers)
        for row in section['rows']:
            if y < 70:
                p.showPage()
                y, col_width = new_page(f'{heading} (cont.)', headers)
            for i, cell in enumerate(row):
                p.drawString(50 + i * col_width, y, str(cell))
            y -= 16
        totals_row = section.get('totals_row')
        if totals_row:
            y -= 8
            p.line(50, y, width - 50, y)
            y -= 16
            p.setFont('Helvetica-Bold', 9)
            for i, cell in enumerate(totals_row):
                p.drawString(50 + i * col_width, y, str(cell))

    p.showPage()
    p.save()
    buffer.seek(0)
    return FileResponse(buffer, as_attachment=False, filename=filename)
