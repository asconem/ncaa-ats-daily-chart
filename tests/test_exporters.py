import io
import unittest
import openpyxl

from src.exporters import COLUMNS, COLUMN_WIDTHS, generate_excel_bytes, generate_pdf_bytes


SAMPLE_ROWS = [
    {
        "Away": "UConn",
        "Home": "Duke",
        "Market": "CONN +3.5",
        "A Cover %": "66.7%",
        "H Cover %": "33.3%",
        "Avg Conf": "33.4",
        "ATS +/-": "+5.2",
        "Time": "7:00 PM",
        "_a_cov_num": 66.7,
        "_h_cov_num": 33.3,
        "_avg_conf_num": 33.4,
        "_ats_pm_num": 5.2,
        "_away_canonical": "University of Connecticut",
        "_home_canonical": "Duke University",
    },
    {
        "Away": "Northern Iowa",
        "Home": "Michigan State",
        "Market": "MSU -27.5",
        "A Cover %": "50.0%",
        "H Cover %": "100.0%",
        "Avg Conf": "50.0",
        "ATS +/-": "+8.2",
        "Time": "8:00 PM",
        "_a_cov_num": 50.0,
        "_h_cov_num": 100.0,
    },
]


class ExporterTests(unittest.TestCase):
    def test_generate_excel_bytes_structure_and_styling(self):
        xlsx_bytes = generate_excel_bytes(SAMPLE_ROWS)
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))

        self.assertEqual(wb.sheetnames, ["Daily Chart"])
        ws = wb["Daily Chart"]

        # Verify dimensions: 1 header row + 2 data rows, 8 columns (excludes _-prefixed keys)
        self.assertEqual(ws.max_row, 3)
        self.assertEqual(ws.max_column, 8)

        # Verify column widths A-H
        for col_letter, expected_width in COLUMN_WIDTHS.items():
            self.assertEqual(ws.column_dimensions[col_letter].width, expected_width)

        # Verify header row values and styling
        header_values = [ws.cell(row=1, column=i).value for i in range(1, 9)]
        self.assertEqual(header_values, COLUMNS)

        for col_idx in range(1, 9):
            cell = ws.cell(row=1, column=col_idx)
            self.assertEqual(cell.font.name, "Calibri")
            self.assertEqual(cell.font.size, 11)
            self.assertTrue(cell.font.bold)
            self.assertEqual(cell.alignment.horizontal, "center")
            self.assertEqual(cell.alignment.vertical, "center")
            for side in (cell.border.left, cell.border.right, cell.border.top, cell.border.bottom):
                self.assertEqual(side.style, "thin")

        # Verify data rows values and styling
        row2_values = [ws.cell(row=2, column=i).value for i in range(1, 9)]
        self.assertEqual(
            row2_values,
            ["UConn", "Duke", "CONN +3.5", "66.7%", "33.3%", "33.4", "+5.2", "7:00 PM"],
        )
        for col_idx in range(1, 9):
            cell = ws.cell(row=2, column=col_idx)
            self.assertEqual(cell.font.name, "Calibri")
            self.assertEqual(cell.font.size, 11)
            self.assertFalse(cell.font.bold)
            self.assertEqual(cell.alignment.horizontal, "center")
            self.assertEqual(cell.alignment.vertical, "center")
            for side in (cell.border.left, cell.border.right, cell.border.top, cell.border.bottom):
                self.assertEqual(side.style, "thin")

    def test_generate_excel_bytes_empty_rows(self):
        xlsx_bytes = generate_excel_bytes([])
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        ws = wb["Daily Chart"]
        self.assertEqual(ws.max_row, 1)
        self.assertEqual([ws.cell(row=1, column=i).value for i in range(1, 9)], COLUMNS)

    def test_generate_pdf_bytes_valid_pdf_signature(self):
        pdf_bytes = generate_pdf_bytes(SAMPLE_ROWS)
        self.assertIsInstance(pdf_bytes, bytes)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertIn(b"%%EOF", pdf_bytes)

        empty_pdf = generate_pdf_bytes([])
        self.assertTrue(empty_pdf.startswith(b"%PDF-"))


class GradedExporterTests(unittest.TestCase):
    def test_excel_colors_cover_all_eight_cells_and_ungraded_remains_unfilled(self):
        rows = [{**SAMPLE_ROWS[0], "_ats_result": result} for result in ("WIN", "PUSH", "LOSS", "PENDING", "NO_LINE")]
        sheet = openpyxl.load_workbook(io.BytesIO(generate_excel_bytes(rows))).active
        self.assertEqual(sheet.max_column, 8)
        for i, color in enumerate(("DCFCE7", "FEF9C3", "FEE2E2", None, None), 2):
            for cell in sheet[i]:
                if color:
                    self.assertEqual(cell.fill.fgColor.rgb[-6:], color)
                else:
                    self.assertIsNone(cell.fill.fill_type)

    def test_pdf_row_background_commands(self):
        from unittest.mock import patch
        from reportlab.platypus import Table
        from reportlab.lib.colors import HexColor
        rows = [{**SAMPLE_ROWS[0], "_ats_result": result} for result in ("WIN", "PUSH", "LOSS", "PENDING", "NO_LINE")]
        tables = []
        def capture(*args, **kwargs):
            table = Table(*args, **kwargs)
            tables.append(table)
            return table
        with patch("src.exporters.Table", side_effect=capture):
            generate_pdf_bytes(rows)
        self.assertEqual(tables[0]._bkgrndcmds, [
            ("BACKGROUND", (0, i), (-1, i), HexColor(color))
            for i, color in enumerate(("#DCFCE7", "#FEF9C3", "#FEE2E2"), 1)])


if __name__ == "__main__":
    unittest.main()
