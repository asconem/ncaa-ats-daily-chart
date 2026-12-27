import asyncio
import io
import unittest
import tempfile
import json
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
    def setUp(self):
        from src.archive import ArchiveStore
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patcher = patch.object(app, "archive_store", ArchiveStore(temporary.name))
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def test_get_index_includes_mobile_viewport_and_responsive_rules(self):
        status, body = asyncio.run(request_response("/"))
        self.assertEqual(status, 200)
        html = body.decode()
        self.assertIn('id="syncButton" class="btn btn-primary"', html)
        self.assertNotIn('id="refreshButton"', html)
        self.assertIn('id="chartLegend"', html)
        self.assertIn("Green = Win", html)
        self.assertIn("Yellow = Game in progress", html)
        self.assertIn("Red = Loss", html)
        self.assertIn("table.daily-chart tbody tr.in-progress", html)
        self.assertIn('r._in_progress ? "in-progress" : ""', html)
        self.assertNotIn("Archived dates:", html)
        self.assertNotIn("archive-dates", html)
        self.assertIn("archived days | Overall:", html)
        self.assertIn("Generation-2 Fade &amp; Watchlist Tracker", html)
        self.assertIn("Forward OOS (12-24+)", html)
        self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1.0"', html)
        self.assertIn("@media (max-width: 640px)", html)
        # Browser checks cover computed layout; this guards the served template contract.
        mobile = html.split("@media (max-width: 640px)", 1)[1].split("</style>", 1)[0]
        for rule in ("padding: 10px", "padding: 14px 12px 20px", "font-size: 16px",
                     "min-height: 40px", "flex: 1 1 100%", "flex: 1 1 calc(50% - 4px)",
                     "flex-wrap: wrap", "overflow-wrap: anywhere", "100dvh - 24px",
                     "flex-direction: column", ".analysis-grid table { width: 100%; }"):
            with self.subTest(rule=rule):
                self.assertIn(rule, mobile)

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

    def test_index_script_defaults_to_chronological_time_sort(self):
        status, body = asyncio.run(request_response("/"))
        self.assertEqual(status, 200)
        script = body.decode().split("<script>", 1)[1].split("</script>", 1)[0]
        for contract in ('let sortDirection = { 7: true };',
                         'let activeSort = { key: "Time", asc: true, isNumeric: false, isTime: true };',
                         'function parseTimeMinutes(timeStr)', 'Number.MAX_SAFE_INTEGER',
                         'parseTimeMinutes(a["Time"])', 'parseTimeMinutes(b["Time"])',
                         'isTime: colIdx === 7'):
            self.assertIn(contract, script)

    def test_chart_sync_and_exports_use_chronological_times(self):
        expected = ["11:00 AM", "12:00 PM", "1:00 PM", "10:00 PM", "TBD"]
        games = [{**SAMPLE_GAMES[0], "event_id": str(i), "time": t}
                 for i, t in enumerate(["10:00 PM", "TBD", "1:00 PM", "11:00 AM", "12:00 PM"])]
        with patch("app.fetch_espn_games", return_value=games), \
             patch("app.fetch_teamrankings_ats", return_value=SAMPLE_ATS):
            for route, method in (("/api/chart", "GET"), ("/api/sync-scores", "POST")):
                status, payload = asyncio.run(request_json(route, method, "date=2026-11-14"))
                self.assertEqual(status, 200)
                self.assertEqual([r["Time"] for r in payload["rows"]], expected)
            excel = asyncio.run(app.export_excel(date="2026-11-14"))
            sheet = openpyxl.load_workbook(io.BytesIO(excel.body)).active
            self.assertEqual([r[7] for r in sheet.iter_rows(min_row=2, values_only=True)], expected)
            with patch("app.generate_pdf_bytes", wraps=app.generate_pdf_bytes) as builder:
                pdf = asyncio.run(app.export_pdf(date="2026-11-14"))
                self.assertEqual([r["Time"] for r in builder.call_args.args[0]], expected)
                self.assertTrue(pdf.body.startswith(b"%PDF"))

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


async def request_response(path, method="GET", query=""):
    """Exercise FastAPI routing/validation without an optional HTTP test client."""
    messages = []
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    async def send(message):
        messages.append(message)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
             "query_string": query.encode(), "root_path": "", "headers": [],
             "server": ("test", 80), "client": ("test", 123)}
    await app.app(scope, receive, send)
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return status, body


async def request_json(path, method="GET", query=""):
    status, body = await request_response(path, method, query)
    return status, json.loads(body)


class ArchiveEndpointTests(unittest.TestCase):
    setUp = FastApiAppTests.setUp

    def test_sync_captures_missing_pregame_line_then_skips_tr_and_keeps_picks(self):
        from src.processor import build_daily_chart_rows
        from src.archive import SNAPSHOT_FIELDS
        for date in ("2026-11-13", "2026-11-14"):
            with self.subTest(date=date), patch("app.today_eastern", return_value="2026-11-13"), \
                 patch("src.archive.today_eastern", return_value="2026-11-13"):
                unlined = {**SAMPLE_GAMES[0], "event_id": "late-line",
                           "away_spread": None, "home_spread": None, "raw_odds_details": ""}
                control = {**SAMPLE_GAMES[0], "event_id": "locked"}
                original = build_daily_chart_rows([unlined, control], SAMPLE_ATS)
                app.archive_store.save_day(date, original)
                posted = {**SAMPLE_GAMES[0], "event_id": "late-line"}
                moved = {**control, "away_spread": 8.5, "home_spread": -8.5}
                with patch("app.fetch_espn_games", return_value=[posted, moved]) as espn, \
                     patch("app.fetch_teamrankings_ats", return_value=SAMPLE_ATS) as tr:
                    status, result = asyncio.run(request_json("/api/sync-scores", "POST", "date=" + date))
                self.assertEqual(status, 200)
                espn.assert_called_once_with(date)
                tr.assert_called_once_with()
                self.assertEqual(result["rows"][0]["_market_spread"], 3.5)
                self.assertEqual(result["rows"][0]["Market"], "CONN +3.5")
                self.assertEqual(result["rows"][0]["A Cover %"], "66.7%")
                self.assertEqual(app.archive_store.load_day(date)["rows"], result["rows"])
                for key in SNAPSHOT_FIELDS:
                    self.assertEqual(result["rows"][1][key], original[1][key])
                completed = [{**g, "away_spread": None, "home_spread": None,
                              "is_final": True, "away_score": 71, "home_score": 74}
                             for g in (posted, control)]
                with patch("app.fetch_espn_games", return_value=completed) as espn, \
                     patch("app.fetch_teamrankings_ats") as tr:
                    status, synced = asyncio.run(request_json("/api/sync-scores", "POST", "date=" + date))
                self.assertEqual(status, 200)
                espn.assert_called_once_with(date)
                tr.assert_not_called()
                self.assertEqual(synced["summary"]["wins"], 2)
                for before, after in zip(result["rows"], synced["rows"]):
                    for key in SNAPSHOT_FIELDS:
                        self.assertEqual(after[key], before[key])

    def test_sync_new_d1_game_fetches_tr_but_non_d1_does_not(self):
        from src.processor import build_daily_chart_rows
        date = "2026-11-13"
        original = {**SAMPLE_GAMES[0], "event_id": "existing"}
        non_d1 = {**SAMPLE_GAMES[0], "event_id": "non-d1", "away_id": "99999999"}
        new = {**SAMPLE_GAMES[0], "event_id": "new"}
        app.archive_store.save_day(date, build_daily_chart_rows([original], SAMPLE_ATS))
        with patch("app.today_eastern", return_value=date), patch("src.archive.today_eastern", return_value=date):
            for games, expected_count, needs_ats in (([original, non_d1], 1, False),
                                                      ([original, non_d1, new], 2, True),
                                                      ([original, new], 2, False)):
                with self.subTest(count=expected_count, needs_ats=needs_ats), \
                     patch("app.fetch_espn_games", return_value=games) as espn, \
                     patch("app.fetch_teamrankings_ats", return_value=SAMPLE_ATS) as tr:
                    status, result = asyncio.run(request_json("/api/sync-scores", "POST", "date=" + date))
                    self.assertEqual(status, 200)
                    self.assertEqual(result["count"], expected_count)
                    espn.assert_called_once_with(date)
                    if needs_ats:
                        tr.assert_called_once_with()
                        self.assertEqual(result["rows"][1]["A Cover %"], "66.7%")
                        self.assertEqual(result["rows"][1]["Market"], "CONN +3.5")
                    else:
                        tr.assert_not_called()

    def test_sync_skips_tr_for_historical_or_final_unlined_archive(self):
        from src.processor import build_daily_chart_rows
        for date, is_final in (("2026-11-12", False), ("2026-11-13", True)):
            with self.subTest(date=date), patch("app.today_eastern", return_value="2026-11-13"), \
                 patch("src.archive.today_eastern", return_value="2026-11-13"):
                game = {**SAMPLE_GAMES[0], "away_spread": None, "home_spread": None,
                        "raw_odds_details": "", "is_final": is_final}
                app.archive_store.save_day(date, build_daily_chart_rows([game], SAMPLE_ATS))
                with patch("app.fetch_espn_games", return_value=[{**SAMPLE_GAMES[0], "is_final": is_final}]) as espn, \
                     patch("app.fetch_teamrankings_ats") as tr:
                    status, result = asyncio.run(request_json("/api/sync-scores", "POST", "date=" + date))
                self.assertEqual(status, 200)
                espn.assert_called_once_with(date)
                tr.assert_not_called()
                self.assertIsNone(result["rows"][0]["_market_spread"])

    def test_chart_sync_and_exports_exclude_fresh_and_archived_non_d1_games(self):
        from src.processor import build_daily_chart_rows
        from pathlib import Path
        from src.exporters import generate_pdf_bytes
        date = "2020-01-02"
        good = build_daily_chart_rows(SAMPLE_GAMES, SAMPLE_ATS)[0]
        legacy = {**good, "Away": "Viterbo", "_away_canonical": None, "_event_id": "non-d1"}
        games = [SAMPLE_GAMES[0], {**SAMPLE_GAMES[0], "away_id": "99999999", "away_name": "Viterbo"}]
        path = Path(app.archive_store.directory) / f"{date}.json"
        path.write_text(json.dumps({"date": date, "rows": [legacy, good], "summary": {"total_games": 2}}))
        with patch("app.fetch_espn_games", return_value=games), patch("app.fetch_teamrankings_ats", return_value=SAMPLE_ATS):
            status, chart = asyncio.run(request_json("/api/chart", query="date=" + date))
            self.assertEqual(status, 200)
            self.assertEqual(chart["rows"], [good])
            self.assertEqual(chart["summary"]["total_games"], 1)
            excel = asyncio.run(app.export_excel(date=date))
            with patch("app.generate_pdf_bytes", wraps=generate_pdf_bytes) as pdf_builder:
                pdf = asyncio.run(app.export_pdf(date=date))
                self.assertEqual(pdf_builder.call_args.args[0], [good])
            self.assertTrue(pdf.body.startswith(b"%PDF"))
            sheet = openpyxl.load_workbook(io.BytesIO(excel.body)).active
            self.assertEqual(sheet.max_row, 2)
            self.assertEqual(sheet.cell(2, 1).value, "UConn")
        completed = [{**g, "is_final": True, "away_score": 71, "home_score": 74} for g in games]
        with patch("app.fetch_espn_games", return_value=completed), patch("app.fetch_teamrankings_ats") as tr:
            status, synced = asyncio.run(request_json("/api/sync-scores", "POST", "date=" + date))
            tr.assert_not_called()
        self.assertEqual(status, 200)
        self.assertEqual(synced["count"], 1)
        self.assertEqual(synced["summary"]["wins"], 1)
        self.assertEqual(synced["rows"][0]["A Cover %"], good["A Cover %"])
        self.assertEqual(len(json.loads(path.read_text())["rows"]), 1)

    def test_sync_existing_archive_one_scoreboard_request_no_tr_and_exports_lock(self):
        from src.processor import build_daily_chart_rows
        date = "2020-01-02"
        original = build_daily_chart_rows(SAMPLE_GAMES, SAMPLE_ATS)
        app.archive_store.save_day(date, original)
        completed = [{**SAMPLE_GAMES[0], "away_spread": None, "home_spread": None,
                      "raw_odds_details": "", "is_final": True, "away_score": 71,
                      "home_score": 74, "status_detail": "Final"}]
        with patch("app.fetch_espn_games", return_value=completed) as espn, patch("app.fetch_teamrankings_ats") as tr:
            status, result = asyncio.run(request_json("/api/sync-scores", "POST", "date=" + date))
        self.assertEqual(status, 200)
        espn.assert_called_once_with(date)
        tr.assert_not_called()
        self.assertEqual(result["summary"]["wins"], 1)
        self.assertEqual(result["rows"][0]["Market"], "CONN +3.5")
        self.assertEqual(result["rows"][0]["_score_display"], "71-74")
        status, archive = asyncio.run(request_json("/api/archive"))
        self.assertEqual(status, 200)
        self.assertEqual(archive["dates"][0]["date"], date)
        self.assertEqual(archive["analysis"]["wins"], 1)
        self.assertEqual(archive["analysis"]["discovery_cutoff"], "2026-12-08")
        self.assertEqual(len(archive["analysis"]["frozen_patterns"]), 4)
        self.assertEqual({t["code"] for t in archive["analysis"]["theories"]},
                         {"DC", "OH", "H15", "BB", "EQ", "F60"})
        self.assertIn("baselines", archive["analysis"])
        self.assertIn("side_role", archive["analysis"])
        self.assertIn("periods", archive["analysis"])
        with patch("app.fetch_espn_games", return_value=completed), patch("app.fetch_teamrankings_ats", return_value={}):
            excel = asyncio.run(app.export_excel(date=date))
            pdf = asyncio.run(app.export_pdf(date=date))
        sheet = openpyxl.load_workbook(io.BytesIO(excel.body)).active
        self.assertEqual(sheet.cell(2, 3).value, "CONN +3.5")
        self.assertEqual(sheet.cell(2, 4).value, "66.7%")
        self.assertEqual(sheet.cell(2, 1).fill.fgColor.rgb[-6:], "DCFCE7")
        self.assertTrue(pdf.body.startswith(b"%PDF"))

    def test_new_archive_fetches_tr_once_and_default_date_is_eastern(self):
        with patch("app.today_eastern", return_value="2026-11-13"), patch("app.fetch_espn_games", return_value=SAMPLE_GAMES) as espn, patch("app.fetch_teamrankings_ats", return_value=SAMPLE_ATS) as tr:
            status, payload = asyncio.run(request_json("/api/sync-scores", "POST"))
        self.assertEqual(status, 200)
        self.assertEqual(payload["date"], "2026-11-13")
        espn.assert_called_once_with("2026-11-13")
        tr.assert_called_once()
        self.assertEqual(payload["summary"]["pending"], 1)
        with patch("app.today_eastern", return_value="2026-11-13"), patch("app.fetch_espn_games", return_value=SAMPLE_GAMES), patch("app.fetch_teamrankings_ats", return_value=SAMPLE_ATS):
            status, payload = asyncio.run(request_json("/api/chart"))
        self.assertEqual(payload["date"], "2026-11-13")

    def test_default_sync_scores_finalizes_pending_previous_day_then_skips_when_final(self):
        from src.processor import build_daily_chart_rows
        from src.archive import SNAPSHOT_FIELDS
        yesterday = "2026-11-14"
        today = "2026-11-15"
        yesterday_pregame = build_daily_chart_rows(
            [{**SAMPLE_GAMES[0], "event_id": "late-night", "is_final": False}],
            SAMPLE_ATS,
        )
        app.archive_store.save_day(yesterday, yesterday_pregame)

        yesterday_completed = [
            {
                **SAMPLE_GAMES[0],
                "event_id": "late-night",
                "away_spread": None,
                "home_spread": None,
                "raw_odds_details": "",
                "is_final": True,
                "away_score": 78,
                "home_score": 70,
                "status_detail": "Final",
            }
        ]
        today_games = [{**SAMPLE_GAMES[0], "event_id": "today-game", "is_final": False}]

        def fake_espn(requested_date):
            if requested_date == yesterday:
                return yesterday_completed
            if requested_date == today:
                return today_games
            raise AssertionError(f"Unexpected date: {requested_date}")

        with patch("app.today_eastern", return_value=today), \
             patch("src.archive.today_eastern", return_value=today), \
             patch("app.fetch_espn_games", side_effect=fake_espn) as espn, \
             patch("app.fetch_teamrankings_ats", return_value=SAMPLE_ATS) as tr:
            status, payload = asyncio.run(request_json("/api/sync-scores", "POST"))

        self.assertEqual(status, 200)
        self.assertEqual(payload["date"], today)
        self.assertEqual([call.args[0] for call in espn.call_args_list], [yesterday, today])
        tr.assert_called_once_with()

        updated_yesterday = app.archive_store.load_day(yesterday)
        self.assertEqual(updated_yesterday["summary"]["wins"], 1)
        self.assertEqual(updated_yesterday["summary"]["pending"], 0)
        self.assertEqual(updated_yesterday["rows"][0]["_score_display"], "78-70")
        for key in SNAPSHOT_FIELDS:
            self.assertEqual(updated_yesterday["rows"][0][key], yesterday_pregame[0][key])

        # Once yesterday has no non-final rows, a subsequent default sync only fetches today.
        with patch("app.today_eastern", return_value=today), \
             patch("src.archive.today_eastern", return_value=today), \
             patch("app.fetch_espn_games", return_value=today_games) as espn_second, \
             patch("app.fetch_teamrankings_ats") as tr_second:
            status_second, _ = asyncio.run(request_json("/api/sync-scores", "POST"))

        self.assertEqual(status_second, 200)
        espn_second.assert_called_once_with(today)
        tr_second.assert_not_called()

    def test_invalid_dates_fail_before_network_and_sync_errors_preserve_archive(self):
        for route, method in (("/api/chart", "GET"), ("/api/sync-scores", "POST"), ("/api/export/excel", "GET"), ("/api/export/pdf", "GET")):
            with patch("app.fetch_espn_games") as espn:
                status, _ = asyncio.run(request_json(route, method, "date=2026-02-30"))
                self.assertEqual(status, 422)
                espn.assert_not_called()
        with patch("app.fetch_espn_games", side_effect=RuntimeError("timeout")):
            status, payload = asyncio.run(request_json("/api/sync-scores", "POST", "date=2026-11-13"))
        self.assertEqual(status, 500)
        self.assertEqual(payload["detail"], "timeout")
        self.assertIsNone(app.archive_store.load_day("2026-11-13"))
        with patch.object(app.archive_store, "compute_archive_analysis", side_effect=RuntimeError("archive boom")):
            status, payload = asyncio.run(request_json("/api/archive", "GET"))
        self.assertEqual(status, 500)
        self.assertEqual(payload["detail"], "archive boom")

    def test_vercel_schedule_config_targets_daily_1130_et_sync_scores(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        config_path = root / "vercel.json"
        self.assertTrue(config_path.exists())
        config = json.loads(config_path.read_text(encoding="utf-8"))
        schedule = config.get("schedules", {}).get("daily-pregame-sync", {})
        self.assertEqual(schedule.get("schedule"), "30 11 * * *")
        self.assertEqual(schedule.get("timezone"), "America/New_York")
        self.assertEqual(schedule.get("path"), "/api/sync-scores")
        self.assertEqual(schedule.get("requestMethod"), "POST")
        ignore_cmd = config.get("ignoreCommand", "")
        self.assertIn("chore\\(archive\\):", ignore_cmd)
        self.assertIn("[skip ci\\]", ignore_cmd)
        self.assertIn("app.py", config.get("functions", {}))
        reqs = (root / "requirements.txt").read_text(encoding="utf-8").lower()
        for unused in ("pandas", "numpy", "lxml", "python-multipart"):
            self.assertNotIn(unused, reqs)


if __name__ == "__main__":
    unittest.main()
