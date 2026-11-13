import asyncio
import io
import unittest
from unittest.mock import patch
import openpyxl
from fastapi import HTTPException
from starlette.requests import Request

import app


SAMPLE_GAMES = [
    {
        "away_id": "41",
        "away_name": "UConn",
        "away_full_name": "UConn Huskies",
        "away_abbrev": "CONN",
        "home_id": "150",
        "home_name": "Duke",
        "home_full_name": "Duke Blue Devils",
        "home_abbrev": "DUKE",
        "away_spread": 3.5,
        "home_spread": -3.5,
        "raw_odds_details": "DUKE -3.5",
        "time": "7:00 PM",
    }
]

SAMPLE_ATS = {
    "UConn": {
        "team_name": "UConn",
        "cover_pct": 66.7,
        "ats_plus_minus": 5.2,
        "ats_plus_minus_str": "+5.2",
    },
    "Duke": {
        "team_name": "Duke",
        "cover_pct": 33.3,
        "ats_plus_minus": -1.5,
        "ats_plus_minus_str": "-1.5",
    },
}


def make_request(path="/"):
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": [],
        "query_string": b"",
    }
    return Request(scope)


class FastApiAppTests(unittest.TestCase):
    def test_index_renders_template_with_explicit_and_default_date(self):
        req = make_request("/")
        resp = asyncio.run(app.index(req, date="2026-11-13"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["selected_date"], "2026-11-13")

        resp_default = asyncio.run(app.index(req, date=None))
        self.assertEqual(resp_default.status_code, 200)
        self.assertRegex(resp_default.context["selected_date"], r"^\d{4}-\d{2}-\d{2}$")

    def test_get_chart_data_returns_rows_and_handles_errors(self):
        with patch("app.fetch_espn_games", return_value=SAMPLE_GAMES), patch(
            "app.fetch_teamrankings_ats", return_value=SAMPLE_ATS
        ):
            payload = asyncio.run(app.get_chart_data(date="2026-11-13"))

        self.assertEqual(payload["date"], "2026-11-13")
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["rows"][0]["Market"], "CONN +3.5")

        with patch("app.fetch_espn_games", side_effect=RuntimeError("Upstream timeout")):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(app.get_chart_data(date="2026-11-13"))
            self.assertEqual(ctx.exception.status_code, 500)
            self.assertIn("Upstream timeout", ctx.exception.detail)

    def test_export_excel_returns_valid_xlsx_and_handles_errors(self):
        with patch("app.fetch_espn_games", return_value=SAMPLE_GAMES), patch(
            "app.fetch_teamrankings_ats", return_value=SAMPLE_ATS
        ):
            resp = asyncio.run(app.export_excel(date="2026-11-13"))

        self.assertEqual(
            resp.media_type,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn('filename="daily_chart_2026-11-13.xlsx"', resp.headers["Content-Disposition"])
        wb = openpyxl.load_workbook(io.BytesIO(resp.body))
        self.assertEqual(wb["Daily Chart"].max_row, 2)

        with patch("app.fetch_espn_games", side_effect=RuntimeError("Excel error")):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(app.export_excel(date=None))
            self.assertEqual(ctx.exception.status_code, 500)

    def test_export_pdf_returns_valid_pdf_and_handles_errors(self):
        with patch("app.fetch_espn_games", return_value=SAMPLE_GAMES), patch(
            "app.fetch_teamrankings_ats", return_value=SAMPLE_ATS
        ):
            resp = asyncio.run(app.export_pdf(date=None))

        self.assertEqual(resp.media_type, "application/pdf")
        self.assertIn('filename="daily_chart_today.pdf"', resp.headers["Content-Disposition"])
        self.assertTrue(resp.body.startswith(b"%PDF-"))

        with patch("app.fetch_teamrankings_ats", side_effect=RuntimeError("PDF error")):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(app.export_pdf(date="2026-11-13"))
            self.assertEqual(ctx.exception.status_code, 500)


if __name__ == "__main__":
    unittest.main()
