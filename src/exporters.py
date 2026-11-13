import io
from typing import List, Dict, Any
import openpyxl
from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

COLUMNS = ["Away", "Home", "Market", "A Cover %", "H Cover %", "Avg Conf", "ATS +/-", "Time"]
RESULT_COLORS = {"WIN": "DCFCE7", "PUSH": "FEF9C3", "LOSS": "FEE2E2"}

COLUMN_WIDTHS = {
    "A": 25.0,
    "B": 13.0,
    "C": 15.0,
    "D": 12.0,
    "E": 13.0,
    "F": 13.0,
    "G": 13.0,
    "H": 13.0,
}


def generate_excel_bytes(rows: List[Dict[str, Any]]) -> bytes:
    """
    Produces an exact structural and stylistic match to daily_chart(1).xlsx:
    - Sheet name: 'Daily Chart'
    - Font: Calibri 11pt (Header bold=True, Data bold=False)
    - Alignment: horizontal='center', vertical='center'
    - Borders: thin black border on all 4 sides of every cell
    - Exact column widths A-H
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Daily Chart"

    header_font = Font(name="Calibri", size=11, bold=True)
    data_font = Font(name="Calibri", size=11, bold=False)
    center_align = Alignment(horizontal="center", vertical="center")
    thin_side = Side(border_style="thin", color="000000")
    thin_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    # Set exact column widths
    for col_letter, width in COLUMN_WIDTHS.items():
        ws.column_dimensions[col_letter].width = width

    # Write Header Row (Row 1)
    for col_idx, col_name in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=col_name)
        cell.font = header_font
        cell.alignment = center_align
        cell.border = thin_border

    # Write Data Rows
    for row_idx, row_data in enumerate(rows, start=2):
        for col_idx, col_name in enumerate(COLUMNS, start=1):
            val = str(row_data.get(col_name, ""))
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.font = data_font
            cell.alignment = center_align
            cell.border = thin_border
            color = RESULT_COLORS.get(row_data.get("_ats_result"))
            if color:
                cell.fill = PatternFill(fill_type="solid", fgColor=color)

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer.getvalue()


def generate_pdf_bytes(rows: List[Dict[str, Any]]) -> bytes:
    """
    Produces a clean, single/multi-page PDF table matching the uploaded daily_chart.pdf layout.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=24,
        rightMargin=24,
        topMargin=24,
        bottomMargin=24,
    )

    table_data = [COLUMNS]
    for r in rows:
        table_data.append([str(r.get(c, "")) for c in COLUMNS])

    # Proportional column widths totaling ~560pt (letter width 612pt - margins)
    col_widths = [125, 95, 70, 55, 55, 55, 50, 55]

    pdf_table = Table(table_data, colWidths=col_widths, repeatRows=1)
    pdf_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ]
        )
    )

    pdf_table.setStyle(TableStyle([
        ("BACKGROUND", (0, i), (-1, i), colors.HexColor("#" + RESULT_COLORS[row["_ats_result"]]))
        for i, row in enumerate(rows, start=1) if row.get("_ats_result") in RESULT_COLORS
    ]))
    doc.build([pdf_table])
    buffer.seek(0)
    return buffer.getvalue()
