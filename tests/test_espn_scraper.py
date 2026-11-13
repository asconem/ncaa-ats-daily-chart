import unittest
from unittest.mock import Mock, patch
import requests

from src.espn_scraper import parse_spread_from_odds, fetch_espn_games


class EspnScraperTests(unittest.TestCase):
    def test_parse_spread_empty_or_none(self):
        self.assertEqual(
            parse_spread_from_odds([], "CONN", "DUKE"),
            {"raw_details": "", "home_spread": None, "away_spread": None},
        )
        self.assertEqual(
            parse_spread_from_odds([{}], "CONN", "DUKE"),
            {"raw_details": "", "home_spread": None, "away_spread": None},
        )

    def test_parse_spread_pick_em_variants(self):
        for label in ("PK", "pk", "EVEN", "even", "PICK", "Pick"):
            with self.subTest(label=label):
                res = parse_spread_from_odds([{"details": label}], "CONN", "DUKE")
                self.assertEqual(res, {"raw_details": "PK", "home_spread": 0.0, "away_spread": 0.0})

    def test_parse_spread_home_and_away_favorites(self):
        # Home favorite
        res_home = parse_spread_from_odds([{"details": "DUKE -6.5"}], "CONN", "DUKE")
        self.assertEqual(res_home, {"raw_details": "DUKE -6.5", "home_spread": -6.5, "away_spread": 6.5})

        # Away favorite
        res_away = parse_spread_from_odds([{"details": "CONN -4.0"}], "CONN", "DUKE")
        self.assertEqual(res_away, {"raw_details": "CONN -4.0", "away_spread": -4.0, "home_spread": 4.0})

        # Abbreviations with special characters (& and -)
        res_special = parse_spread_from_odds([{"details": "L-MD -2.5"}], "L-MD", "A&M")
        self.assertEqual(res_special, {"raw_details": "L-MD -2.5", "away_spread": -2.5, "home_spread": 2.5})

    def test_parse_spread_fallback_to_team_odds(self):
        # Home favorite via homeTeamOdds when details is non-standard
        odds_home_fav = [
            {
                "details": "Line TBD",
                "spread": 8.5,
                "homeTeamOdds": {"favorite": True},
                "awayTeamOdds": {"favorite": False},
            }
        ]
        self.assertEqual(
            parse_spread_from_odds(odds_home_fav, "CONN", "DUKE"),
            {"raw_details": "Line TBD", "home_spread": -8.5, "away_spread": 8.5},
        )

        # Away favorite via awayTeamOdds
        odds_away_fav = [
            {
                "details": "Line TBD",
                "spread": -5.0,
                "homeTeamOdds": {"favorite": False},
                "awayTeamOdds": {"favorite": True},
            }
        ]
        self.assertEqual(
            parse_spread_from_odds(odds_away_fav, "CONN", "DUKE"),
            {"raw_details": "Line TBD", "away_spread": -5.0, "home_spread": 5.0},
        )

        # Invalid spread value falls back gracefully to None
        odds_bad = [
            {
                "details": "Invalid",
                "spread": "not-a-number",
                "homeTeamOdds": {"favorite": True},
            }
        ]
        self.assertEqual(
            parse_spread_from_odds(odds_bad, "CONN", "DUKE"),
            {"raw_details": "Invalid", "home_spread": None, "away_spread": None},
        )

    def test_fetch_espn_games_sorts_chronologically_and_skips_incomplete_events(self):
        payload = {
            "events": [
                {"id": "no_comps", "competitions": []},
                {"id": "one_team", "competitions": [{"competitors": [{"homeAway": "home", "team": {"id": "1"}}]}]},
                {
                    "id": "late_game",
                    "competitions": [
                        {
                            "date": "2026-11-14T02:00:00Z",  # 9:00 PM ET
                            "competitors": [
                                {"homeAway": "away", "team": {"id": "12", "location": "Arizona", "displayName": "Arizona Wildcats", "abbreviation": "ARIZ"}},
                                {"homeAway": "home", "team": {"id": "2", "location": "Auburn", "displayName": "Auburn Tigers", "abbreviation": "AUB"}},
                            ],
                            "odds": [{"details": "ARIZ -2.5"}],
                        }
                    ],
                },
                {
                    "id": "tbd_game",
                    "competitions": [
                        {
                            "date": "invalid-date",
                            "competitors": [
                                {"homeAway": "away", "team": {"id": "41", "location": "UConn", "displayName": "UConn Huskies", "abbreviation": "CONN"}},
                                {"homeAway": "home", "team": {"id": "150", "location": "Duke", "displayName": "Duke Blue Devils", "abbreviation": "DUKE"}},
                            ],
                            "odds": [],
                        }
                    ],
                },
                {
                    "id": "early_game",
                    "competitions": [
                        {
                            "date": "2026-11-13T23:30:00Z",  # 6:30 PM ET
                            "competitors": [
                                {"homeAway": "away", "team": {"id": "221", "location": "Pittsburgh", "displayName": "Pittsburgh Panthers", "abbreviation": "PITT"}},
                                {"homeAway": "home", "team": {"id": "2086", "location": "Butler", "displayName": "Butler Bulldogs", "abbreviation": "BUT"}},
                            ],
                            "odds": [{"details": "BUT -3.5"}],
                        }
                    ],
                },
            ]
        }
        mock_resp = Mock()
        mock_resp.json.return_value = payload

        with patch("src.espn_scraper.requests.get", return_value=mock_resp) as mock_get:
            games = fetch_espn_games()

        self.assertEqual(len(games), 3)
        self.assertEqual([g["event_id"] for g in games], ["early_game", "late_game", "tbd_game"])
        self.assertEqual(games[0]["time"], "6:30 PM")
        self.assertEqual(games[1]["time"], "9:00 PM")
        self.assertEqual(games[2]["time"], "TBD")
        self.assertEqual(mock_get.call_args.kwargs["params"]["groups"], "50")

    def test_fetch_espn_games_propagates_http_errors(self):
        mock_resp = Mock()
        mock_resp.raise_for_status.side_effect = requests.HTTPError("ESPN API 503")
        with patch("src.espn_scraper.requests.get", return_value=mock_resp):
            with self.assertRaises(requests.HTTPError):
                fetch_espn_games("2026-11-13")


if __name__ == "__main__":
    unittest.main()
