import unittest

from unittest.mock import patch
from src.processor import format_spread, build_daily_chart_rows, load_team_mappings, match_team_in_ats


class ProcessorTests(unittest.TestCase):
    def test_format_spread_all_cases(self):
        self.assertEqual(format_spread("DUKE", None, ""), "N/A")
        self.assertEqual(format_spread("DUKE", None, "DUKE -3.5"), "DUKE -3.5")
        self.assertEqual(format_spread("DUKE", 0.0), "DUKE PK")
        self.assertEqual(format_spread("CONN", 4.5), "CONN +4.5")
        self.assertEqual(format_spread("DUKE", -4.5), "DUKE -4.5")

    def test_legacy_mappings_loader_and_match_wrapper(self):
        mappings = load_team_mappings()
        self.assertIn("UConn", mappings)
        with patch("src.processor.CONFIG_PATH", "/nonexistent/team_mappings.json"):
            self.assertEqual(load_team_mappings(), {})
        ats = {"UConn": {"team_name": "UConn", "cover_pct": 66.7, "ats_plus_minus": 5.2, "ats_plus_minus_str": "+5.2"}}
        matched = match_team_in_ats("UConn", "UConn Huskies", ats, mappings)
        self.assertEqual(matched["team_name"], "UConn")

    def test_non_d1_away_home_or_both_are_excluded(self):
        from tests.test_team_mapper import game, stats
        ats = {"UConn": stats("UConn", 60, 2), "Duke": stats("Duke", 40, -1)}
        for sides in (("away",), ("home",), ("away", "home")):
            # Unknown IDs remain authoritative even with D1 names and ATS data.
            for data in (ats, {}):
                with self.subTest(sides=sides, has_ats=bool(data)):
                    self.assertEqual(build_daily_chart_rows(
                        [game(**{f"{side}_id": "99999999" for side in sides})], data), [])

    def test_zero_cover_pct_selected_over_d1_with_missing_stats(self):
        from tests.test_team_mapper import game, stats
        for side, team, market in (("away", "UConn", "CONN +3.5"),
                                   ("home", "Duke", "DUKE +3.5")):
            with self.subTest(side=side):
                changes = {} if side == "away" else {"away_spread": -3.5, "home_spread": 3.5}
                row = build_daily_chart_rows([game(**changes)], {team: stats(team, 0, -11.8)})[0]
                self.assertEqual(row["Market"], market)
                self.assertEqual(row["ATS +/-"], "-11.8")
                self.assertEqual(row["_market_side"], side)
                self.assertEqual(row["A Cover %"], "0.0%" if side == "away" else "N/A")
                self.assertEqual(row["H Cover %"], "0.0%" if side == "home" else "N/A")


class GradingTests(unittest.TestCase):
    def test_both_sides_favorite_underdog_and_pick_em_results(self):
        from src.processor import grade_market_pick
        # These are margins from the selected team's perspective, independent of home/away.
        for side in ("away", "home"):
            for spread, picked, opponent, result, margin in [
                (-3, 80, 75, "WIN", 2), (-3, 77, 75, "LOSS", -1), (-3, 78, 75, "PUSH", 0),
                (3, 73, 75, "WIN", 1), (3, 71, 75, "LOSS", -1), (3, 72, 75, "PUSH", 0),
                (0, 80, 75, "WIN", 5), (0, 75, 80, "LOSS", -5), (0, 75, 75, "PUSH", 0),
            ]:
                away, home = (picked, opponent) if side == "away" else (opponent, picked)
                with self.subTest(side=side, spread=spread, result=result):
                    self.assertEqual(grade_market_pick(side, spread, away, home, True),
                                     {"_ats_result": result, "_ats_margin": margin})
                    self.assertEqual(grade_market_pick(side, spread, away, home, False)["_ats_result"], "PENDING")
                    self.assertEqual(grade_market_pick(side, None, away, home, True)["_ats_result"], "NO_LINE")
        for away, home in ((None, 70), (70, None), (None, None)):
            self.assertEqual(grade_market_pick("home", 0, away, home, True)["_ats_result"], "PENDING")

    def test_in_progress_flag_set_only_for_non_final_live_games(self):
        from tests.test_team_mapper import game, stats
        ats = {"UConn": stats("UConn", 60, 2), "Duke": stats("Duke", 40, -1)}
        pregame_row = build_daily_chart_rows([game(status_state="pre", is_final=False)], ats)[0]
        self.assertNotIn("_in_progress", pregame_row)

        live_row = build_daily_chart_rows(
            [game(status_state="in", is_final=False, away_score=31, home_score=28, status_detail="4:12 - 1st Half")],
            ats,
        )[0]
        self.assertTrue(live_row.get("_in_progress"))
        self.assertEqual(live_row["_ats_result"], "PENDING")

        final_row = build_daily_chart_rows(
            [game(status_state="post", is_final=True, away_score=75, home_score=70, status_detail="Final")],
            ats,
        )[0]
        self.assertNotIn("_in_progress", final_row)
        self.assertEqual(final_row["_ats_result"], "WIN")


if __name__ == "__main__":
    unittest.main()
