import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.archive import ArchiveStore, SNAPSHOT_FIELDS, compute_day_summary
from src.processor import build_daily_chart_rows
from tests.test_app import SAMPLE_GAMES, SAMPLE_ATS


def sample(**changes):
    return build_daily_chart_rows([{**SAMPLE_GAMES[0], "event_id": "one", **changes}], SAMPLE_ATS)[0]


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ArchiveStore(self.temp.name)
        self.date = "2020-01-02"

    def test_removed_odds_and_changed_stats_preserve_pick_and_grade(self):
        original = sample()
        self.store.merge_and_save_day(self.date, [original])
        fresh = sample(away_spread=None, home_spread=None, raw_odds_details="",
                       away_score=71, home_score=74, is_final=True, status_detail="Final/OT")
        fresh.update({"A Cover %": "0.0%", "H Cover %": "100.0%", "Avg Conf": "100.0",
                      "ATS +/-": "-9.0", "_market_side": "home", "_market_team": "Duke",
                      "_a_cov_num": 0, "_h_cov_num": 100, "_avg_conf_num": 100, "_ats_pm_num": -9})
        result = self.store.merge_and_save_day(self.date, [fresh])[0]
        for key in SNAPSHOT_FIELDS:
            self.assertEqual(result[key], original[key], key)
        self.assertEqual((result["_ats_result"], result["_ats_margin"], result["_score_display"]),
                         ("WIN", 0.5, "71-74"))
        self.assertEqual(self.store.load_day(self.date)["summary"]["wins"], 1)
        # A repeated sync does not duplicate games, and corrected scores regrade.
        fresh["_home_score"] = 75
        rows = self.store.merge_and_save_day(self.date, [fresh])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["_ats_result"], "LOSS")

    def test_valid_snapshot_locks_even_if_new_line_available(self):
        self.store.merge_and_save_day("2099-01-01", [sample()])
        result = self.store.merge_and_save_day("2099-01-01", [sample(away_spread=8.5, home_spread=-8.5)])[0]
        self.assertEqual(result["_market_spread"], 3.5)

    def test_no_line_can_gain_pregame_line_and_missing_games_survive(self):
        self.store.merge_and_save_day("2099-01-01", [sample(away_spread=None, home_spread=None)])
        rows = self.store.merge_and_save_day("2099-01-01", [sample()])
        self.assertEqual(rows[0]["_market_spread"], 3.5)
        self.assertEqual(self.store.merge_and_save_day("2099-01-01", []), rows)

    def test_historical_stats_preserved_without_line_and_name_fallback(self):
        old = sample(event_id=None, away_spread=None, home_spread=None)
        self.store.save_day(self.date, [old], {"source": "test"})
        fresh = sample(away_spread=None, home_spread=None)
        fresh["A Cover %"] = "99.0%"
        result = self.store.merge_and_save_day(self.date, [fresh])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["A Cover %"], "66.7%")
        self.assertEqual(result[0]["_event_id"], "one")
        self.assertEqual(self.store.load_day(self.date)["metadata"], {"source": "test"})
        result = self.store.merge_and_save_day(self.date, [{**fresh, "_event_id": None}])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["_event_id"], "one")

    def test_distinct_ids_with_same_teams_are_not_conflated(self):
        self.store.save_day(self.date, [sample()])
        self.assertEqual(len(self.store.merge_and_save_day(self.date, [sample(event_id="two")])), 2)

    def test_summary_and_analysis_boundaries_exclude_pending_and_push_denominator(self):
        rows = []
        for conf, spread, ats, result in [(0, -3, 1, "WIN"), (14.9, 3, 0, "LOSS"),
                (15, 0, -1, "PUSH"), (29.9, -1, 2, "WIN"), (30, 1, -2, "LOSS"),
                (49.9, -1, 0, "WIN"), (50, 1, 1, "WIN")]:
            rows.append({**sample(), "_avg_conf_num": conf, "_market_spread": spread,
                         "_ats_pm_num": ats, "_ats_result": result})
        rows += [{**sample(), "_ats_result": "PENDING"}, {**sample(), "_ats_result": "NO_LINE"}]
        summary = compute_day_summary(rows)
        self.assertEqual(summary, dict(total_games=9, graded_games=7, wins=4, losses=2,
                                       pushes=1, pending=1, no_line=1, win_pct=66.7))
        self.store.save_day(self.date, rows)
        self.store.save_day("2020-01-03", [])
        analysis = self.store.compute_archive_analysis()
        self.assertEqual((analysis["days_archived"], analysis["total_graded"], analysis["win_pct"]), (2, 7, 66.7))
        self.assertEqual([s["graded_games"] for s in analysis["avg_conf"].values()], [2, 2, 2, 1])
        self.assertEqual([s["wins"] for s in analysis["market_role"].values()], [3, 1, 0])
        self.assertEqual([s["losses"] for s in analysis["ats_direction"].values()], [0, 2])
        self.assertEqual(analysis["history"][0]["date"], "2020-01-03")
        self.assertIsNone(compute_day_summary([])["win_pct"])
        self.assertIsNone(compute_day_summary([{"_ats_result": "PUSH"}])["win_pct"])

    def test_readonly_fallback_reads_bundled_history_and_overlays_updates(self):
        fallback = Path(self.temp.name) / "fallback"
        self.store.save_day(self.date, [sample()])
        store = ArchiveStore(self.temp.name, fallback)
        original_write = store._write
        def readonly(directory, filename, payload):
            if directory == store.directory:
                raise OSError(errno.EROFS, "read-only")
            return original_write(directory, filename, payload)
        with patch.object(store, "_write", side_effect=readonly):
            store.merge_and_save_day(self.date, [sample(is_final=True, away_score=80, home_score=78)])
            store.save_day("2020-01-03", [])
        restarted = ArchiveStore(self.temp.name, fallback)
        self.assertEqual(restarted.load_day(self.date)["summary"]["wins"], 1)
        self.assertEqual(restarted.compute_archive_analysis()["days_archived"], 2)
        self.assertEqual(len(list(fallback.glob("*.json"))), 2)
        self.assertEqual(list(fallback.glob("*.tmp")), [])

    def test_invalid_dates_rejected_and_empty_store(self):
        self.assertEqual(self.store.compute_archive_analysis()["days_archived"], 0)
        self.assertIsNone(self.store.load_day(self.date))
        for value in ("../test", "2026-02-30", "20261113"):
            with self.assertRaises(ValueError):
                self.store.load_day(value)

    def test_github_persistence_pushes_changes_and_skips_unchanged(self):
        gh_store = ArchiveStore(self.temp.name, github_token="ghp_test", github_repo="owner/repo")
        row = sample()
        with patch("src.archive.requests.get") as mock_get, patch("src.archive.requests.put") as mock_put:
            mock_get.return_value.status_code = 404
            mock_put.return_value.ok = True
            mock_put.return_value.status_code = 201
            mock_put.return_value.json.return_value = {"content": {"sha": "sha123"}}

            # First save pushes to GitHub with [skip ci]
            gh_store.save_day(self.date, [row])
            self.assertEqual(mock_put.call_count, 1)
            put_body = mock_put.call_args.kwargs["json"]
            self.assertIn("[skip ci]", put_body["message"])

            # Saving identical rows/summary does not make a redundant PUT
            gh_store.save_day(self.date, [row])
            self.assertEqual(mock_put.call_count, 1)

            # Updating with final score triggers a new PUT with the previous sha
            scored = sample(away_score=80, home_score=75, is_final=True, status_detail="Final")
            gh_store.merge_and_save_day(self.date, [scored])
            self.assertEqual(mock_put.call_count, 2)
            self.assertEqual(mock_put.call_args.kwargs["json"].get("sha"), "sha123")
