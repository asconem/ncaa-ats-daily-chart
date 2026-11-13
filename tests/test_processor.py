import unittest

from src.processor import format_spread, build_daily_chart_rows


class ProcessorTests(unittest.TestCase):
    def test_format_spread_all_cases(self):
        self.assertEqual(format_spread("DUKE", None, ""), "N/A")
        self.assertEqual(format_spread("DUKE", None, "DUKE -3.5"), "DUKE -3.5")
        self.assertEqual(format_spread("DUKE", 0.0), "DUKE PK")
        self.assertEqual(format_spread("CONN", 4.5), "CONN +4.5")
        self.assertEqual(format_spread("DUKE", -4.5), "DUKE -4.5")

    def test_d1_with_zero_cover_pct_still_selected_over_non_d1_opponent(self):
        """When a D1 team has 0.0% Cover % and plays a non-D1 opponent (None),
        the D1 team must still be selected for Market and ATS +/- rather than
        tying 0.0 == 0.0 and picking the non-D1 side."""
        ats = {
            "Kentucky": {
                "team_name": "Kentucky",
                "cover_pct": 0.0,
                "ats_plus_minus": -11.8,
                "ats_plus_minus_str": "-11.8",
            }
        }
        # Case 1: Non-D1 Away vs D1 Home (0.0%)
        game_home_d1 = {
            "away_id": "999999",
            "away_name": "Viterbo",
            "away_full_name": "Viterbo V-Hawks",
            "away_abbrev": "VIT",
            "home_id": "96",
            "home_name": "Kentucky",
            "home_full_name": "Kentucky Wildcats",
            "home_abbrev": "UK",
            "away_spread": -2.5,  # Even if away had a negative spread, D1 team must win selection
            "home_spread": 2.5,
            "raw_odds_details": "",
            "time": "7:00 PM",
        }
        row1 = build_daily_chart_rows([game_home_d1], ats)[0]
        self.assertEqual(row1["A Cover %"], "N/A")
        self.assertEqual(row1["H Cover %"], "0.0%")
        self.assertEqual(row1["Market"], "UK +2.5")
        self.assertEqual(row1["ATS +/-"], "-11.8")

        # Case 2: D1 Away (0.0%) vs Non-D1 Home
        game_away_d1 = {
            "away_id": "96",
            "away_name": "Kentucky",
            "away_full_name": "Kentucky Wildcats",
            "away_abbrev": "UK",
            "home_id": "999999",
            "home_name": "Viterbo",
            "home_full_name": "Viterbo V-Hawks",
            "home_abbrev": "VIT",
            "away_spread": -15.0,
            "home_spread": 15.0,
            "raw_odds_details": "UK -15.0",
            "time": "7:00 PM",
        }
        row2 = build_daily_chart_rows([game_away_d1], ats)[0]
        self.assertEqual(row2["A Cover %"], "0.0%")
        self.assertEqual(row2["H Cover %"], "N/A")
        self.assertEqual(row2["Market"], "UK -15.0")
        self.assertEqual(row2["ATS +/-"], "-11.8")

    def test_both_non_d1_teams_produce_na_cover_and_zero_ats_pm(self):
        game_non_d1 = {
            "away_id": "888888",
            "away_name": "Viterbo",
            "away_full_name": "Viterbo V-Hawks",
            "away_abbrev": "VIT",
            "home_id": "999999",
            "home_name": "Corban",
            "home_full_name": "Corban Warriors",
            "home_abbrev": "COR",
            "away_spread": None,
            "home_spread": None,
            "raw_odds_details": "",
            "time": "8:00 PM",
        }
        row = build_daily_chart_rows([game_non_d1], {})[0]
        self.assertEqual(row["A Cover %"], "N/A")
        self.assertEqual(row["H Cover %"], "N/A")
        self.assertEqual(row["Market"], "N/A")
        self.assertEqual(row["Avg Conf"], "0.0")
        self.assertEqual(row["ATS +/-"], "0.0")
        self.assertIsNone(row["_away_canonical"])
        self.assertIsNone(row["_home_canonical"])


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


if __name__ == "__main__":
    unittest.main()
