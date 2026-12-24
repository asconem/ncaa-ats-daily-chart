import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import base64
import json
import os
import requests

from src.archive import (
    ArchiveStore,
    DISCOVERY_CUTOFF_DATE,
    GEN2_CUTOFF_DATE,
    SNAPSHOT_FIELDS,
    _USEasternFallbackTz,
    _git_blob_sha,
    _time_sort_key,
    compute_day_summary,
    compute_edge_stats,
    compute_slate_baselines,
    enrich_graded_rows_with_streaks,
)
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

    def test_time_sort_key_handles_noon_midnight_minutes_and_unknowns(self):
        for value, expected in [("12:00 AM", (0, 0, 0)), ("11:00 AM", (0, 11, 0)),
                                ("12:00 PM", (0, 12, 0)), ("1:00 PM", (0, 13, 0)),
                                ("10:30 PM", (0, 22, 30)), ("11:59 PM", (0, 23, 59))]:
            with self.subTest(value=value):
                self.assertEqual(_time_sort_key({"Time": value}), expected)
        for value in ("TBD", "", None, 123, "25:00 PM", "1:60 PM", "bad"):
            self.assertEqual(_time_sort_key({"Time": value}), (1, 99, 99))
        self.assertEqual(_time_sort_key({}), (1, 99, 99))

    def test_save_and_load_sort_times_stably_without_changing_rows(self):
        times = ["10:00 PM", "1:00 PM", "TBD", "12:00 PM", "11:00 AM", "1:00 PM"]
        rows = [sample(event_id=str(i), time=t) for i, t in enumerate(times)]
        expected = [rows[i] for i in (4, 3, 1, 5, 0, 2)]
        saved = self.store.save_day(self.date, rows)
        self.assertEqual(saved["rows"], expected)
        self.assertEqual([r["Time"] for r in rows], times)
        path = Path(self.temp.name) / f"{self.date}.json"
        self.assertEqual(json.loads(path.read_text())["rows"], expected)
        # An already sorted save is a no-op, including its timestamps.
        self.assertEqual(self.store.save_day(self.date, rows), saved)
        dirty = {**saved, "rows": rows}
        path.write_text(json.dumps(dirty))
        loaded = self.store.load_day(self.date)
        self.assertEqual(loaded["rows"], expected)
        # A sorted load must not hide the need to rewrite an unsorted file.
        self.store.merge_and_save_day(self.date, [], archived=loaded)
        self.assertEqual(json.loads(path.read_text())["rows"], expected)
        self.store.github_token = "test-token"
        with patch.object(self.store, "_fetch_github_day", return_value=dirty):
            self.assertEqual(self.store.load_day(self.date)["rows"], expected)
        path.unlink()
        self.store._memory_cache[f"{self.date}.json"] = dirty
        self.assertEqual(self.store.load_day(self.date, _skip_github=True)["rows"], expected)

    def test_merge_reorders_updated_tipoffs_and_preserves_locked_picks(self):
        rows = [sample(event_id=str(i), time=t) for i, t in enumerate(
            ["11:00 AM", "12:00 PM", "1:00 PM", "10:00 PM", "TBD"])]
        self.store.save_day(self.date, rows)
        fresh = [sample(event_id="0", time="10:00 PM", away_spread=9.5),
                 sample(event_id="3", time="11:00 AM", away_spread=9.5)]
        merged = self.store.merge_and_save_day(self.date, fresh, scores_only=True)
        self.assertEqual([r["_event_id"] for r in merged], ["3", "1", "2", "0", "4"])
        self.assertEqual([r["Time"] for r in merged],
                         ["11:00 AM", "12:00 PM", "1:00 PM", "10:00 PM", "TBD"])
        for row in merged:
            for key in SNAPSHOT_FIELDS:
                self.assertEqual(row[key], rows[int(row["_event_id"])][key])
        self.assertEqual(self.store.load_day(self.date)["rows"], merged)
        path = Path(self.temp.name) / f"{self.date}.json"
        self.assertEqual(json.loads(path.read_text())["rows"], merged)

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

    def test_swapped_away_home_for_same_event_id_preserves_team_alignment(self):
        original = sample()
        self.store.save_day(self.date, [original])
        swapped_game = {
            **SAMPLE_GAMES[0],
            "event_id": "one",
            "away_id": SAMPLE_GAMES[0]["home_id"],
            "away_name": SAMPLE_GAMES[0]["home_name"],
            "away_full_name": SAMPLE_GAMES[0]["home_full_name"],
            "away_abbrev": SAMPLE_GAMES[0]["home_abbrev"],
            "home_id": SAMPLE_GAMES[0]["away_id"],
            "home_name": SAMPLE_GAMES[0]["away_name"],
            "home_full_name": SAMPLE_GAMES[0]["away_full_name"],
            "home_abbrev": SAMPLE_GAMES[0]["away_abbrev"],
            "away_spread": None,
            "home_spread": None,
            "away_score": 74,
            "home_score": 71,
            "is_final": True,
            "status_detail": "Final",
        }
        swapped_fresh = build_daily_chart_rows([swapped_game], {})[0]
        merged = self.store.merge_and_save_day(self.date, [swapped_fresh], scores_only=True)[0]
        self.assertEqual((merged["Away"], merged["Home"]), ("Duke", "UConn"))
        self.assertEqual((merged["A Cover %"], merged["H Cover %"]), ("33.3%", "66.7%"))
        self.assertEqual((merged["_away_matched"], merged["_home_matched"]), ("Duke", "UConn"))
        self.assertEqual(merged["Market"], "CONN +3.5")
        self.assertEqual(merged["_market_side"], "home")
        self.assertEqual(merged["_ats_result"], "WIN")
        self.assertEqual(merged["_ats_margin"], 0.5)

        # Also verify home -> away flip when the home side was originally selected
        home_picked = {**original, "_market_side": "home", "_market_team": "Duke",
                       "_market_abbrev": "DUKE", "_market_spread": -3.5, "Market": "DUKE -3.5"}
        self.store.save_day("2020-01-03", [home_picked])
        merged_home_to_away = self.store.merge_and_save_day("2020-01-03", [swapped_fresh], scores_only=True)[0]
        self.assertEqual(merged_home_to_away["_market_side"], "away")
        self.assertEqual(merged_home_to_away["Market"], "DUKE -3.5")
        self.assertEqual(merged_home_to_away["_ats_result"], "LOSS")
        self.assertEqual(merged_home_to_away["_ats_margin"], -0.5)

    def test_non_d1_rows_removed_from_load_merge_save_and_analysis(self):
        good = sample(away_score=60, home_score=80, is_final=True)
        bad = []
        for side in ("away", "home"):
            for value in (None, ""):
                bad.append({**sample(event_id=f"{side}-{value}", away_score=90,
                                     home_score=70, is_final=True), f"_{side}_canonical": value})
        # Interleave legacy rows to check merge indexes after filtering.
        dirty = {"date": self.date, "rows": [bad[0], good, *bad[1:]],
                 "summary": compute_day_summary([good, *bad]), "metadata": {"source": "legacy"}}
        path = Path(self.temp.name) / f"{self.date}.json"
        path.write_text(json.dumps(dirty))
        loaded = self.store.load_day(self.date)
        self.assertEqual(loaded["rows"], [good])
        self.assertEqual(loaded["summary"], compute_day_summary([good]))
        analysis = self.store.compute_archive_analysis()
        self.assertEqual((analysis["total_graded"], analysis["wins"], analysis["losses"]), (1, 0, 1))
        self.assertEqual(analysis["history"][0]["total_games"], 1)
        for groups in ("avg_conf", "market_role", "ats_direction"):
            self.assertEqual(sum(bucket["graded_games"] for bucket in analysis[groups].values()), 1)
        for archived in (None, dirty, loaded):
            with self.subTest(archived=archived is not None):
                path.write_text(json.dumps(dirty))
                rows = self.store.merge_and_save_day(self.date, [*bad, good], archived=archived)
                self.assertEqual(rows, [good])
                self.assertEqual(json.loads(path.read_text())["rows"], [good])
        path.write_text(json.dumps(dirty))
        saved = self.store.save_day(self.date, [*bad, good])
        self.assertEqual(saved["rows"], [good])
        self.assertEqual(json.loads(path.read_text())["summary"], compute_day_summary([good]))
        # Minimal synthetic/legacy rows without canonical keys remain supported.
        synthetic = {"_ats_result": "PUSH"}
        self.assertEqual(self.store.save_day(self.date, [synthetic])["rows"][0]["_ats_result"], "PUSH")

    def test_non_d1_filter_applies_to_remote_and_memory_loads(self):
        good = sample()
        dirty = {"rows": [good, {**good, "_home_canonical": None}], "summary": {"total_games": 2}}
        self.store.github_token = "test-token"
        with patch.object(self.store, "_fetch_github_day", return_value=dirty):
            self.assertEqual(self.store.load_day(self.date)["rows"], [good])
        self.store._memory_cache[f"{self.date}.json"] = dirty
        self.assertEqual(self.store.load_day(self.date, _skip_github=True)["summary"]["total_games"], 1)

    def test_interrupted_finals_repaired_on_load_save_merge_and_analysis(self):
        control = sample(event_id="completed", away_score=80, home_score=75,
                         is_final=True, status_detail="Final/OT")
        path = Path(self.temp.name) / f"{self.date}.json"
        for detail in ("Postponed", "CANCELED", "Cancelled", "Suspended", "Delayed"):
            for spread in (-13.5, None):
                broken = {**sample(event_id="401926073"), "Away": "Pepperdine", "Home": "Oregon",
                          "Market": "ORE -13.5" if spread is not None else "N/A",
                          "_market_side": "home", "_market_spread": spread,
                          "_is_final": True, "_status_detail": detail,
                          "_away_score": 0, "_home_score": 0, "_score_display": "0-0",
                          "_ats_result": "LOSS" if spread is not None else "NO_LINE",
                          "_ats_margin": spread}
                repaired = {**broken, "_is_final": False, "_status_detail": "",
                            "_away_score": None, "_home_score": None, "_score_display": "",
                            "_ats_result": "PENDING" if spread is not None else "NO_LINE",
                            "_ats_margin": None}
                expected = [repaired, control]
                dirty = {"date": self.date, "created_at": "2020-01-02T00:00:00Z",
                         "rows": [broken, control], "summary": compute_day_summary([broken, control]),
                         "metadata": {"source": "legacy"}}
                for operation in ("load", "save", "merge_raw", "merge_loaded"):
                    with self.subTest(detail=detail, spread=spread, operation=operation):
                        path.write_text(json.dumps(dirty))
                        if operation == "load":
                            result = self.store.load_day(self.date)
                        elif operation == "save":
                            # Loading first must not hide a dirty file with unchanged NO_LINE counts.
                            result = self.store.save_day(self.date, self.store.load_day(self.date)["rows"])
                        else:
                            archived = self.store.load_day(self.date) if operation == "merge_loaded" else None
                            merged = self.store.merge_and_save_day(self.date, [], archived=archived)
                            self.assertEqual(merged, expected)
                            result = self.store.load_day(self.date)
                        self.assertEqual(result["rows"], expected)
                        self.assertEqual(result["summary"], compute_day_summary(expected))
                        self.assertEqual(result["metadata"], dirty["metadata"])
                        self.assertEqual(result["created_at"], dirty["created_at"])
                        analysis = self.store.compute_archive_analysis()
                        self.assertEqual((analysis["total_graded"], analysis["wins"], analysis["losses"]), (1, 1, 0))
                        self.assertEqual(analysis["history"][0], {"date": self.date, **compute_day_summary(expected)})
                        for group in ("avg_conf", "market_role", "ats_direction"):
                            self.assertEqual(sum(b["graded_games"] for b in analysis[group].values()), 1)
                        if operation != "load":
                            persisted = json.loads(path.read_text())
                            self.assertEqual(persisted["rows"], expected)
                            self.assertEqual(persisted["summary"], compute_day_summary(expected))
                            with patch.object(self.store, "_write") as write:
                                self.assertEqual(self.store.save_day(self.date, expected), persisted)
                                write.assert_not_called()

    def test_interrupted_final_cleanup_applies_to_all_archive_sources(self):
        broken = {**sample(is_final=True, away_score=0, home_score=0, status_detail="Postponed"),
                  "_market_side": "home", "_market_spread": -13.5,
                  "_ats_result": "LOSS", "_ats_margin": -13.5}
        repaired = {**broken, "_is_final": False, "_away_score": None, "_home_score": None,
                    "_status_detail": "", "_score_display": "", "_ats_result": "PENDING", "_ats_margin": None}
        dirty = {"rows": [broken], "summary": compute_day_summary([broken])}
        filename = f"{self.date}.json"
        for source in ("local", "fallback", "memory", "github"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                store = ArchiveStore(Path(directory) / "local", Path(directory) / "fallback")
                if source == "local":
                    store._write(store.directory, filename, dirty)
                elif source == "fallback":
                    store._write(store.fallback_directory, filename, dirty)
                elif source == "memory":
                    store._memory_cache[filename] = dirty
                else:
                    store.github_token = "test-token"
                response = Mock(status_code=200)
                response.json.return_value = {"sha": "remote-sha", "content":
                    base64.b64encode(json.dumps(dirty).encode()).decode()}
                with patch("src.archive.requests.get", return_value=response):
                    loaded = store.load_day(self.date)
                self.assertEqual(loaded["rows"], [repaired])
                self.assertEqual(loaded["summary"], compute_day_summary([repaired]))
                self.assertTrue(broken["_is_final"])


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

    def test_in_progress_clock_and_score_ticks_do_not_trigger_saves_or_github_commits(self):
        gh_store = ArchiveStore(self.temp.name, github_token="ghp_test", github_repo="owner/repo")
        pregame = sample()
        with patch("src.archive.requests.get") as mock_get, patch("src.archive.requests.put") as mock_put:
            mock_get.return_value.status_code = 404
            mock_put.return_value.ok = True
            mock_put.return_value.status_code = 201
            mock_put.return_value.json.return_value = {"content": {"sha": "sha_pregame"}}

            # 1. Initial pregame snapshot commits once
            gh_store.save_day(self.date, [pregame])
            self.assertEqual(mock_put.call_count, 1)
            initial_updated_at = gh_store.load_day(self.date, _skip_github=True)["updated_at"]

            # 2. Live 1st/2nd half score & clock ticks (is_final=False) must NOT trigger a save or GitHub PUT
            in_progress_1 = sample(away_score=14, home_score=11, is_final=False, status_detail="12:34 - 1st Half")
            in_progress_2 = sample(away_score=42, home_score=39, is_final=False, status_detail="5:10 - 2nd Half")
            merged_live = gh_store.merge_and_save_day(self.date, [in_progress_1], archived=gh_store.load_day(self.date, _skip_github=True))
            gh_store.merge_and_save_day(self.date, [in_progress_2], archived=gh_store.load_day(self.date, _skip_github=True))
            self.assertEqual(mock_put.call_count, 1)
            self.assertTrue(merged_live[0].get("_in_progress"))
            self.assertIsNone(merged_live[0]["_away_score"])
            self.assertIsNone(merged_live[0]["_home_score"])
            self.assertEqual(merged_live[0]["_status_detail"], "")
            self.assertNotIn("_in_progress", gh_store.load_day(self.date, _skip_github=True)["rows"][0])
            self.assertEqual(gh_store.load_day(self.date, _skip_github=True)["updated_at"], initial_updated_at)

            # 3. Once the game actually goes Final (is_final=True), it saves and commits to GitHub
            final_game = sample(away_score=77, home_score=74, is_final=True, status_detail="Final")
            merged_final = gh_store.merge_and_save_day(self.date, [final_game], archived=gh_store.load_day(self.date, _skip_github=True))
            self.assertEqual(mock_put.call_count, 2)
            self.assertNotIn("_in_progress", merged_final[0])
            self.assertEqual(merged_final[0]["_ats_result"], "WIN")
            self.assertEqual(merged_final[0]["_score_display"], "77-74")
            self.assertEqual(merged_final[0]["_status_detail"], "Final")

    def test_github_conflict_409_retries_with_fresh_sha_and_same_sha_short_circuits(self):
        gh_store = ArchiveStore(self.temp.name, github_token="ghp_test", github_repo="owner/repo")
        row = sample()
        conflict_resp = Mock(ok=False, status_code=409)
        success_resp = Mock(ok=True, status_code=200)
        success_resp.json.return_value = {"content": {"sha": "resolved_sha"}}

        get_404 = Mock(status_code=404)
        get_fresh_sha = Mock(status_code=200)
        get_fresh_sha.json.return_value = {"sha": "remote_sha_v2"}

        with patch("src.archive.requests.get", side_effect=[get_404, get_fresh_sha]) as mock_get, patch(
            "src.archive.requests.put", side_effect=[conflict_resp, success_resp]
        ) as mock_put:
            gh_store.save_day(self.date, [row])
            self.assertEqual(mock_put.call_count, 2)
            self.assertEqual(mock_get.call_count, 2)
            self.assertEqual(mock_put.call_args_list[1].kwargs["json"]["sha"], "remote_sha_v2")
            self.assertEqual(gh_store._github_shas[f"{self.date}.json"], "resolved_sha")

    def test_github_remote_load_and_index_sync_even_when_disk_is_readonly(self):
        # Local directory has 2020-01-02 already matching its git blob sha
        local_row = sample(away_score=80, home_score=75, is_final=True, status_detail="Final")
        self.store.save_day(self.date, [local_row])
        local_bytes = (Path(self.temp.name) / f"{self.date}.json").read_bytes()
        local_sha = _git_blob_sha(local_bytes)

        # Remote GitHub also has a second date 2020-01-03 not present on local disk
        remote_row = sample(away_score=60, home_score=70, is_final=True, status_detail="Final")
        remote_payload = {
            "date": "2020-01-03",
            "created_at": "2020-01-03T00:00:00Z",
            "updated_at": "2020-01-03T01:00:00Z",
            "metadata": {},
            "rows": [remote_row],
            "summary": compute_day_summary([remote_row]),
        }
        remote_raw = (json.dumps(remote_payload, indent=2) + "\n").encode("utf-8")
        remote_sha = _git_blob_sha(remote_raw)
        remote_b64 = base64.b64encode(remote_raw).decode("ascii")

        index_resp = Mock(ok=True, status_code=200)
        index_resp.json.return_value = [
            {"name": f"{self.date}.json", "sha": local_sha},
            {"name": "2020-01-03.json", "sha": remote_sha},
            {"name": "README.md", "sha": "ignored"},
        ]
        file_resp = Mock(ok=True, status_code=200)
        file_resp.json.return_value = {"sha": remote_sha, "content": remote_b64}

        gh_store = ArchiveStore(self.temp.name, fallback_directory=None, github_token="ghp_test", github_repo="owner/repo")

        # Simulate read-only disk when caching remote 2020-01-03.json; _memory_cache must still serve it
        with patch("src.archive.requests.get", side_effect=[index_resp, file_resp]) as mock_get, patch.object(
            gh_store, "_write", side_effect=OSError(errno.EROFS, "read-only")
        ):
            analysis = gh_store.compute_archive_analysis()

        # Only 2 GETs: 1 for directory index, 1 for 2020-01-03.json (2020-01-02.json matched local_sha!)
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(analysis["days_archived"], 2)
        self.assertEqual(analysis["total_graded"], 2)
        self.assertEqual(analysis["wins"], 1)
        self.assertEqual(analysis["losses"], 1)

    def test_github_network_errors_degrade_gracefully_to_local_archive(self):
        gh_store = ArchiveStore(self.temp.name, github_token="ghp_test", github_repo="owner/repo")
        row = sample(away_score=82, home_score=70, is_final=True, status_detail="Final")
        with patch("src.archive.requests.get", side_effect=requests.RequestException("GitHub down")), patch(
            "src.archive.requests.put", side_effect=requests.RequestException("GitHub down")
        ):
            saved = gh_store.save_day(self.date, [row])
            self.assertEqual(saved["summary"]["wins"], 1)
            loaded = gh_store.load_day(self.date)
            self.assertEqual(loaded["summary"]["wins"], 1)
            analysis = gh_store.compute_archive_analysis()
            self.assertEqual(analysis["days_archived"], 1)
            self.assertEqual(analysis["wins"], 1)

    def test_environment_variable_github_config_isolation(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": "env_secret", "GITHUB_REPO": "custom/repo"}):
            isolated = ArchiveStore(self.temp.name)
            self.assertIsNone(isolated.github_token)
            default_store = ArchiveStore()
            self.assertEqual(default_store.github_token, "env_secret")
            self.assertEqual(default_store.github_repo, "custom/repo")

    def test_github_sha_short_circuit_and_non_list_index_response(self):
        self.assertIsNone(self.store._fetch_github_day("2020-01-02.json"))
        self.store._push_github_day("2020-01-02", "2020-01-02.json", {})

        fallback = Path(self.temp.name) / "fallback"
        gh_store = ArchiveStore(self.temp.name, fallback, github_token="ghp_test", github_repo="owner/repo")
        row = sample()
        payload = {
            "date": self.date,
            "created_at": "2020-01-02T00:00:00Z",
            "updated_at": "2020-01-02T00:00:00Z",
            "metadata": {},
            "rows": [row],
            "summary": compute_day_summary([row]),
        }
        # Pre-create file in fallback directory to exercise fallback preference in _cache_local
        gh_store._write(fallback, f"{self.date}.json", payload)
        gh_store._cache_local(f"{self.date}.json", payload)
        raw_bytes = (fallback / f"{self.date}.json").read_bytes()
        matching_sha = _git_blob_sha(raw_bytes)

        # 1. _fetch_github_day returns local payload directly when sha matches local_bytes
        get_match = Mock(ok=True, status_code=200)
        get_match.json.return_value = {"sha": matching_sha}
        with patch("src.archive.requests.get", return_value=get_match):
            fetched = gh_store._fetch_github_day(f"{self.date}.json")
        self.assertEqual(fetched, payload)

        # 2. _push_github_day fetches current_sha when not cached and short-circuits when equal to new_sha
        gh_store._github_shas.clear()
        with patch("src.archive.requests.get", return_value=get_match) as mock_get, patch(
            "src.archive.requests.put"
        ) as mock_put:
            gh_store._push_github_day(self.date, f"{self.date}.json", payload)
            mock_get.assert_called_once()
            mock_put.assert_not_called()

        # 3. _sync_github_index returns empty set when response is non-200 or non-list
        bad_index = Mock(ok=False, status_code=500)
        with patch("src.archive.requests.get", return_value=bad_index):
            self.assertEqual(gh_store._sync_github_index(), set())

    def test_edge_stats_baselines_and_frozen_pattern_discovery_vs_validation_split(self):
        # Verify compute_day_summary keeps its exact 8-key schema while compute_edge_stats adds -110 metrics
        self.assertEqual(
            set(compute_day_summary([])),
            {"total_games", "graded_games", "wins", "losses", "pushes", "pending", "no_line", "win_pct"},
        )
        self.assertEqual(
            compute_edge_stats([{"_ats_result": "PUSH", "_ats_margin": 0.0}]),
            {
                "total_games": 1, "graded_games": 1, "wins": 0, "losses": 0, "pushes": 1,
                "pending": 0, "no_line": 0, "win_pct": None,
                "units_110": 0.0, "roi_110": None, "avg_ats_margin": 0.0,
            },
        )

        # Build representative Early Discovery (<= 2026-12-08), Mid-Dec OOS (12-09..12-23),
        # and Gen-2 Forward OOS (2026-12-24+) rows, including multi-day streak transitions.
        # Day 1 (2026-11-20): Exact-Tie Away Fav -2.5 (Conf == 0.0, ATS +/- -0.5) -> WIN (+3.5)
        # Note: Even with ATS +/- <= 0, Conf == 0 must NOT trigger Non-Tie Paper-Tiger fades!
        disc_tie_fav = {
            **sample(event_id="d1"),
            "Away": "Duke", "Home": "UConn",
            "_away_canonical": "Duke University", "_home_canonical": "University of Connecticut",
            "_market_side": "away", "_market_spread": -2.5, "_away_spread": -2.5, "_home_spread": 2.5,
            "_a_cov_num": 50.0, "_h_cov_num": 50.0, "_avg_conf_num": 0.0, "_ats_pm_num": -0.5,
            "_is_final": True, "_away_score": 80, "_home_score": 74, "_score_display": "80-74",
            "_status_detail": "Final", "_ats_result": "WIN", "_ats_margin": 3.5,
        }
        # Day 2 (2026-12-08): Duke now on +1 ATS streak, UConn on -1 ATS streak.
        # Row 2a: Duke Home Fav -5.5, Conf 25.0 (>=20), ATS +/- -1.2 (<=0) -> WIN (+2.5) ( puts Duke on +2 streak, UConn on -2 )
        disc_paper_fav_win = {
            **sample(event_id="d2"),
            "Away": "UConn", "Home": "Duke",
            "_away_canonical": "University of Connecticut", "_home_canonical": "Duke University",
            "_market_side": "home", "_market_spread": -5.5, "_away_spread": 5.5, "_home_spread": -5.5,
            "_a_cov_num": 40.0, "_h_cov_num": 65.0, "_avg_conf_num": 25.0, "_ats_pm_num": -1.2,
            "_is_final": True, "_away_score": 70, "_home_score": 78, "_score_display": "70-78",
            "_status_detail": "Final", "_ats_result": "WIN", "_ats_margin": 2.5,
        }
        # Day 3 (2026-12-15, Mid-Dec OOS): Duke enters on +2 ATS win streak!
        # Duke Home Fav -8.5, Conf 22.0 (>=20), ATS +/- +6.2 (>+5.0 Blowout Fav) -> Chart LOSS (-6.5), so FADE WINS (+6.5)!
        val_hot_blowout_fav_loss = {
            **sample(event_id="v1"),
            "Away": "UNC", "Home": "Duke",
            "_away_canonical": "University of North Carolina", "_home_canonical": "Duke University",
            "_market_side": "home", "_market_spread": -8.5, "_away_spread": 8.5, "_home_spread": -8.5,
            "_a_cov_num": 48.0, "_h_cov_num": 70.0, "_avg_conf_num": 22.0, "_ats_pm_num": 6.2,
            "_is_final": True, "_away_score": 76, "_home_score": 78, "_score_display": "76-78",
            "_status_detail": "Final", "_ats_result": "LOSS", "_ats_margin": -6.5,
        }
        # Day 4 (2026-12-24, Gen-2 Forward OOS):
        # Row 4a: UConn enters on -2 ATS loss streak -> Bounce-Back Away Dog +4.5, Conf 12.0 -> WIN (+6.5)
        fwd_bounce_dog = {
            **sample(event_id="f1"),
            "Away": "UConn", "Home": "Kansas",
            "_away_canonical": "University of Connecticut", "_home_canonical": "University of Kansas",
            "_market_side": "away", "_market_spread": 4.5, "_away_spread": 4.5, "_home_spread": -4.5,
            "_a_cov_num": 62.0, "_h_cov_num": 50.0, "_avg_conf_num": 12.0, "_ats_pm_num": 1.5,
            "_is_final": True, "_away_score": 72, "_home_score": 70, "_score_display": "72-70",
            "_status_detail": "Final", "_ats_result": "WIN", "_ats_margin": 6.5,
        }
        # Row 4b: UNC enters on +1 ATS win streak (covered vs Duke on 12-15) -> Chasing Winner Dog +3.5, Conf 10.0 -> LOSS (-4.5)
        fwd_chasing_dog_loss = {
            **sample(event_id="f2"),
            "Away": "UNC", "Home": "Kentucky",
            "_away_canonical": "University of North Carolina", "_home_canonical": "University of Kentucky",
            "_market_side": "away", "_market_spread": 3.5, "_away_spread": 3.5, "_home_spread": -3.5,
            "_a_cov_num": 60.0, "_h_cov_num": 50.0, "_avg_conf_num": 10.0, "_ats_pm_num": 2.0,
            "_is_final": True, "_away_score": 67, "_home_score": 75, "_score_display": "67-75",
            "_status_detail": "Final", "_ats_result": "LOSS", "_ats_margin": -4.5,
        }

        self.store.save_day("2026-11-20", [disc_tie_fav])
        self.store.save_day(DISCOVERY_CUTOFF_DATE, [disc_paper_fav_win])
        self.store.save_day("2026-12-15", [val_hot_blowout_fav_loss])
        self.store.save_day("2026-12-24", [fwd_bounce_dog, fwd_chasing_dog_loss])

        analysis = self.store.compute_archive_analysis()
        self.assertEqual(analysis["discovery_cutoff"], "2026-12-08")
        self.assertEqual(analysis["gen2_cutoff"], GEN2_CUTOFF_DATE)
        self.assertEqual(analysis["periods"]["discovery"]["days"], 2)
        self.assertEqual(analysis["periods"]["validation"]["days"], 1)
        self.assertEqual(analysis["periods"]["forward"]["days"], 1)
        self.assertEqual(
            (analysis["periods"]["discovery"]["overall"]["wins"], analysis["periods"]["discovery"]["overall"]["losses"]),
            (2, 0),
        )
        self.assertEqual(
            (analysis["periods"]["validation"]["overall"]["wins"], analysis["periods"]["validation"]["overall"]["losses"]),
            (0, 1),
        )
        self.assertEqual(
            (analysis["periods"]["forward"]["overall"]["wins"], analysis["periods"]["forward"]["overall"]["losses"]),
            (1, 1),
        )

        # Verify Side x Role buckets across all 5 graded games
        self.assertEqual(analysis["side_role"]["Away Favorite"]["wins"], 1)
        self.assertEqual(analysis["side_role"]["Home Favorite"]["wins"], 1)
        self.assertEqual(analysis["side_role"]["Home Favorite"]["losses"], 1)
        self.assertEqual(analysis["side_role"]["Away Underdog"]["wins"], 1)
        self.assertEqual(analysis["side_role"]["Away Underdog"]["losses"], 1)

        # Verify Unconditional Slate Baselines across the 5 games:
        # d1 (Away Fav won -> Dog lost), d2 (Home Fav won -> Dog lost), v1 (Home Fav lost -> Away Dog won),
        # f1 (Away Dog won), f2 (Away Dog lost) => Blind Underdogs went 2-3!
        all_five = [disc_tie_fav, disc_paper_fav_win, val_hot_blowout_fav_loss, fwd_bounce_dog, fwd_chasing_dog_loss]
        baselines = compute_slate_baselines(all_five)
        self.assertEqual((baselines["All Underdogs (non-PK)"]["wins"], baselines["All Underdogs (non-PK)"]["losses"]), (2, 3))
        self.assertEqual((baselines["All Favorites (non-PK)"]["wins"], baselines["All Favorites (non-PK)"]["losses"]), (3, 2))

        # Verify Generation-2 Fade inversion, Exact-Tie isolation, and causal streak rules
        fp = analysis["frozen_patterns"]
        # d2 (Discovery Home Fav Conf 25 ATS -1.2) was a Chart WIN (+2.5) -> FADE LOSS (-2.5)
        # v1 (Mid-Dec Home Fav Conf 22 ATS +6.2, Streak +2) was a Chart LOSS (-6.5) -> FADE WIN (+6.5)!
        double_conf = fp["FADE: Double-Confirm Fav (Fav & Conf >= 15 & [ATS <= 0 or > +5])"]
        self.assertEqual((double_conf["action"], double_conf["category"]), ("fade", "fade"))
        self.assertEqual((double_conf["discovery"]["wins"], double_conf["discovery"]["losses"], double_conf["discovery"]["avg_ats_margin"]), (0, 1, -2.5))
        self.assertEqual((double_conf["validation"]["wins"], double_conf["validation"]["losses"], double_conf["validation"]["avg_ats_margin"]), (1, 0, 6.5))
        self.assertEqual((double_conf["overall"]["wins"], double_conf["overall"]["losses"]), (1, 1))

        # Non-Tie Paper-Tiger Home Fav matches ONLY d2 (excludes d1 Exact-Tie even though d1 had ATS -0.5 <= 0)
        paper_home = fp["FADE: Non-Tie Paper-Tiger Home Fav (Home Fav & Conf > 0 & ATS <= 0)"]
        self.assertEqual(paper_home["overall"]["graded_games"], 1)
        self.assertEqual(paper_home["discovery"]["losses"], 1)

        # Blowout-Margin Fav matches v1 (Chart LOSS -> Fade WIN)
        blowout_fav = fp["FADE: Blowout-Margin Fav (Fav & Conf > 0 & ATS > +5.0)"]
        self.assertEqual((blowout_fav["validation"]["wins"], blowout_fav["validation"]["losses"]), (1, 0))

        # Hot-Streak Fav (2+ ATS win streak) matches v1 (Duke entered 12-15 on +2 streak -> Fade WIN)
        hot_fav = fp["FADE: Hot-Streak Favorite (Fav & Conf > 0 & 2+ ATS Win Streak)"]
        self.assertEqual((hot_fav["validation"]["wins"], hot_fav["overall"]["graded_games"]), (1, 1))

        # Bounce-Back Dog matches f1 in Forward OOS (UConn entered 12-24 on -2 streak -> Pick WIN)
        bounce_dog = fp["PICK: Bounce-Back Underdog (Dog & Conf > 0 & Prior ATS Loss)"]
        self.assertEqual((bounce_dog["forward"]["wins"], bounce_dog["overall"]["graded_games"]), (1, 1))

        # Chasing Winner Dog matches f2 in Forward OOS (UNC entered 12-24 on +1 streak -> Pick LOSS)
        chasing_dog = fp["TRAP: Chasing Winner Dog (Dog & Conf > 0 & Prior ATS Win)"]
        self.assertEqual((chasing_dog["forward"]["losses"], chasing_dog["overall"]["graded_games"]), (1, 1))

        # Exact-Tie Favorites matches d1
        exact_tie = fp["PICK: Exact-Tie Favorites (Conf == 0.0)"]
        self.assertEqual((exact_tie["discovery"]["wins"], exact_tie["overall"]["graded_games"]), (1, 1))

        # Verify PUSH resets streaks and same-day games do not leak into each other
        push_row = {**disc_tie_fav, "_ats_result": "PUSH", "_ats_margin": 0.0}
        enriched_push = enrich_graded_rows_with_streaks([
            ("2026-11-20", [disc_tie_fav]),
            ("2026-11-21", [push_row]),
            ("2026-11-22", [disc_paper_fav_win]),
        ])
        self.assertEqual(enriched_push[0]["_pick_streak"], 0)
        self.assertEqual(enriched_push[1]["_pick_streak"], 1)
        self.assertEqual(enriched_push[2]["_pick_streak"], 0)

        # Verify CLI report builder runs cleanly on isolated directory
        from scripts.analyze_archive import build_report
        cli_report = build_report(directory=Path(self.temp.name), min_team_games=1)
        self.assertEqual(cli_report["discovery"]["overall"]["graded_games"], 2)
        self.assertEqual(cli_report["validation"]["overall"]["graded_games"], 1)
        self.assertEqual(cli_report["forward"]["overall"]["graded_games"], 2)

    def test_us_eastern_fallback_handles_dst_and_standard_time(self):
        from datetime import datetime, timezone
        tz = _USEasternFallbackTz()
        summer = datetime(2026, 7, 15, 23, 0, tzinfo=timezone.utc).astimezone(tz)
        winter = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc).astimezone(tz)
        self.assertEqual((summer.hour, summer.tzname()), (19, "EDT"))
        self.assertEqual((winter.hour, winter.tzname()), (18, "EST"))
