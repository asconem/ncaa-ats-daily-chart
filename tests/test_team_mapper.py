import copy
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.build_team_mappers import build_registry, generate_outputs, load_identities
from scripts.verify_team_mappers import NON_D1, verify
from src.espn_scraper import fetch_espn_games
from src.processor import build_daily_chart_rows, load_team_mappings, match_team_in_ats
from src.team_mapper import REGISTRY_PATH, TeamMapper
from src.teamrankings_scraper import parse_teamrankings_ats


def game(**changes):
    return {
        "away_id": "41", "away_name": "UConn", "away_full_name": "UConn Huskies", "away_abbrev": "CONN",
        "home_id": "150", "home_name": "Duke", "home_full_name": "Duke Blue Devils", "home_abbrev": "DUKE",
        "away_spread": 3.5, "home_spread": -3.5, "raw_odds_details": "DUKE -3.5", "time": "7:00 PM",
        **changes,
    }


def stats(name, cover, margin):
    return {"team_name": name, "cover_pct": cover, "ats_plus_minus": margin, "ats_plus_minus_str": f"{margin:+.1f}"}


class MapperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mapper = TeamMapper()
        cls.records = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))

    def test_complete_bijections_and_every_supported_lookup(self):
        self.assertEqual(len(self.mapper.teams), 365)
        for index in (self.mapper.by_canonical, self.mapper.by_id, self.mapper.by_ats_name):
            self.assertEqual(len(index), 365)
        for team in self.mapper.teams:
            with self.subTest(school=team.canonical_name):
                for api, registry in (("id", "id"), ("location", "location"),
                                      ("shortDisplayName", "short_display_name"),
                                      ("displayName", "display_name"), ("abbreviation", "abbreviation")):
                    value = team.espn[registry]
                    self.assertEqual(self.mapper.resolve_espn_team(value), team)
                    self.assertEqual(self.mapper.resolve_espn_team({api: value}), team)
                for alias in team.espn["aliases"]:
                    self.assertEqual(self.mapper.resolve_espn_team(alias), team)
                self.assertEqual(self.mapper.get_espn_listing(team.canonical_name), team.espn)
                self.assertEqual(self.mapper.resolve_ats_team(self.mapper.get_ats_listing(team.canonical_name)), team)

    def test_independent_expected_cross_source_names(self):
        examples = {
            "41": ("University of Connecticut", "UConn"),
            "2460": ("University of Northern Iowa", "N Iowa"),
            "2546": ("Southeast Missouri State University", "SE Missouri St"),
            "2565": ("Southern Illinois University Edwardsville", "SIU Edward"),
            "2029": ("University of Arkansas at Pine Bluff", "AR-Pine Bluff"),
            "357": ("Texas A&M University-Corpus Christi", "Texas A&M-CC"),
            "28": ("University of California, San Diego", "UCSD"),
            "2540": ("University of California, Santa Barbara", "UCSB"),
        }
        for team_id, (canonical, ats) in examples.items():
            team = self.mapper.resolve_espn_team({"id": team_id})
            self.assertEqual(team.canonical_name, canonical)
            self.assertEqual(self.mapper.get_ats_listing(canonical), ats)

    def test_non_d1_and_near_names_never_fuzzy_match(self):
        ats = {team.teamrankings["name"]: stats(team.teamrankings["name"], 50, 1) for team in self.mapper.teams}
        for name in (*NON_D1, "Duk", "Kentucky St", "UCon", "Northern Iow"):
            with self.subTest(name=name):
                self.assertIsNone(self.mapper.resolve_espn_team(name))
                self.assertIsNone(match_team_in_ats(name, name, ats, load_team_mappings()))
                for side in ("away", "home"):
                    with self.subTest(side=side):
                        changes = {f"{side}_id": "99999999", f"{side}_name": name,
                                   f"{side}_full_name": name}
                        self.assertEqual(build_daily_chart_rows([game(**changes)], ats), [])

    def test_id_authority_competitor_wrapper_and_missing_data(self):
        uconn = self.mapper.resolve_espn_team("41")
        self.assertEqual(self.mapper.resolve_espn_team({"team": {"id": 41, "location": "Duke"}}), uconn)
        self.assertIsNone(self.mapper.resolve_espn_team({"id": "999999", "location": "Duke", "abbreviation": "DUKE"}))
        self.assertEqual(self.mapper.resolve_espn_team({"id": None, "location": "UConn"}), uconn)
        self.assertIsNone(self.mapper.get_ats_stats_for_espn_game_team({"id": "41"}, {}))
        self.assertIsNone(self.mapper.resolve_ats_team("N Iow"))
        self.assertIsNone(self.mapper.resolve_espn_team({}))
        with self.assertRaises(KeyError):
            self.mapper.get_ats_listing("Unknown school")

    def test_collisions_fail_instead_of_overwriting(self):
        for field in ("canonical", "id", "alias", "ats", "slug"):
            records = copy.deepcopy(self.records[:2])
            if field == "canonical":
                records[1]["canonical_name"] = records[0]["canonical_name"]
            elif field == "id":
                records[1]["espn"]["id"] = records[0]["espn"]["id"]
            elif field == "alias":
                records[1]["espn"]["aliases"].append(records[0]["espn"]["location"])
            elif field == "ats":
                records[1]["teamrankings"]["name"] = records[0]["teamrankings"]["name"]
            else:
                records[1]["teamrankings"]["url_slug"] = records[0]["teamrankings"]["url_slug"]
            with self.subTest(field=field), self.assertRaises(ValueError):
                TeamMapper(records=records)

    def test_generated_files_agree(self):
        self.assertTrue(verify()["generated_files_consistent"])


class ChartRegressionTests(unittest.TestCase):
    def setUp(self):
        self.ats = {"UConn": stats("UConn", 60, 2.2), "Duke": stats("Duke", 40, -1.1)}

    def test_ordinary_chart_keeps_eight_columns_and_underdog_market(self):
        row = build_daily_chart_rows([game()], self.ats)[0]
        self.assertEqual({k: v for k, v in row.items() if not k.startswith("_")}, {
            "Away": "UConn", "Home": "Duke", "Market": "CONN +3.5", "A Cover %": "60.0%",
            "H Cover %": "40.0%", "Avg Conf": "20.0", "ATS +/-": "+2.2", "Time": "7:00 PM",
        })
        self.assertEqual(row["_away_canonical"], "University of Connecticut")
        self.assertEqual(row["_home_canonical"], "Duke University")

    def test_names_only_legacy_games_keep_working(self):
        old_game = game()
        del old_game["away_id"], old_game["home_id"]
        self.assertEqual(build_daily_chart_rows([old_game], self.ats), build_daily_chart_rows([game()], self.ats))

    def test_higher_home_cover_and_ties_preserve_market_rules(self):
        self.ats["Duke"] = stats("Duke", 70, 1.5)
        row = build_daily_chart_rows([game()], self.ats)[0]
        self.assertEqual((row["Market"], row["ATS +/-"], row["Avg Conf"]), ("DUKE -3.5", "+1.5", "10.0"))
        self.ats["Duke"] = stats("Duke", 60, 1.5)
        for changes, market in (({}, "DUKE -3.5"), ({"away_spread": -2.0, "home_spread": 2.0}, "CONN -2.0"),
                                ({"away_spread": 0, "home_spread": 0}, "DUKE PK"),
                                ({"away_spread": None, "home_spread": None, "raw_odds_details": ""}, "N/A")):
            self.assertEqual(build_daily_chart_rows([game(**changes)], self.ats)[0]["Market"], market)

    def test_missing_ats_does_not_erase_canonical_identity(self):
        row = build_daily_chart_rows([game()], {"Duke": self.ats["Duke"]})[0]
        self.assertEqual(row["_away_canonical"], "University of Connecticut")
        self.assertEqual(row["A Cover %"], "N/A")
        self.assertEqual(row["Market"], "DUKE -3.5")
        empty_ats_row = build_daily_chart_rows([game()], {})[0]
        self.assertEqual(empty_ats_row["_away_canonical"], "University of Connecticut")
        self.assertEqual(empty_ats_row["_home_canonical"], "Duke University")
        self.assertEqual(empty_ats_row["A Cover %"], "N/A")
        self.assertEqual(empty_ats_row["H Cover %"], "N/A")
        self.assertEqual(build_daily_chart_rows([], self.ats), [])


class ScraperAndSyncTests(unittest.TestCase):
    def test_scoreboard_preserves_ids_names_odds_and_eastern_time(self):
        payload = {"events": [{"id": "game1", "competitions": [{"date": "2026-11-14T00:00:00Z", "competitors": [
            {"homeAway": "home", "team": {"id": "150", "location": "Duke", "displayName": "Duke Blue Devils", "abbreviation": "DUKE"}},
            {"homeAway": "away", "team": {"id": "41", "location": "UConn", "displayName": "UConn Huskies", "abbreviation": "CONN"}},
        ], "odds": [{"details": "DUKE -3.5"}]}]}]}
        response = Mock()
        response.json.return_value = payload
        with patch("src.espn_scraper.requests.get", return_value=response) as fetch:
            result = fetch_espn_games("2026-11-13")[0]
        for key, value in game().items():
            self.assertEqual(result[key], value)
        self.assertEqual(fetch.call_args.kwargs["params"]["dates"], "20261113")

    def test_ats_parser_keeps_exact_name_slug_and_margin(self):
        row = '<tr><td><a href="/ncaa-basketball/team/connecticut-huskies/">UConn</a></td><td>3-2-0</td><td>60.0%</td><td>9.9</td><td>+2.2</td></tr>'
        result = parse_teamrankings_ats('<table class="tr-table"><tbody>' + row + '</tbody></table>')["UConn"]
        self.assertEqual(result["url_slug"], "connecticut-huskies")
        self.assertEqual(result["ats_plus_minus"], 2.2)
        self.assertEqual(result["cover_pct"], 60)
        with self.assertRaises(ValueError):
            parse_teamrankings_ats('<table>' + row + row + '</table>')
        with self.assertRaises(RuntimeError):
            parse_teamrankings_ats('<table></table>')

    def test_sync_requires_exact_membership_and_is_order_independent(self):
        records = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        teams = [{"id": r["espn"]["id"], "location": r["espn"]["location"],
                  "shortDisplayName": r["espn"]["short_display_name"], "displayName": r["espn"]["display_name"],
                  "name": r["espn"]["nickname"], "abbreviation": r["espn"]["abbreviation"]} for r in records]
        ats = {r["teamrankings"]["name"]: {"url_slug": r["teamrankings"]["url_slug"]} for r in records}
        identities = load_identities()
        self.assertEqual(build_registry(list(reversed(teams)), ats, identities), records)
        self.assertEqual(generate_outputs(records), generate_outputs(build_registry(teams, ats, identities)))
        for bad_teams in (teams[:-1], teams[:-1] + [teams[0]], teams[:-1] + [{**teams[-1], "id": "999999"}]):
            with self.assertRaises(ValueError):
                build_registry(bad_teams, ats, identities)
        bad_ats = dict(ats)
        bad_ats["Unexpected team"] = bad_ats.pop(next(iter(bad_ats)))
        with self.assertRaises(ValueError):
            build_registry(teams, bad_ats, identities)

    def test_live_audit_partitions_d1_and_non_d1_games(self):
        records = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        teams = [{api: r["espn"][key] for api, key in (
            ("id", "id"), ("location", "location"), ("shortDisplayName", "short_display_name"),
            ("displayName", "display_name"), ("name", "nickname"), ("abbreviation", "abbreviation"))}
            for r in records]
        ats = {r["teamrankings"]["name"]: {
            **stats(r["teamrankings"]["name"], 50, 1), "url_slug": r["teamrankings"]["url_slug"]}
            for r in records}
        games = [game(away_id="99999999"), game(), game(home_id="99999999"),
                 game(away_id="99999999", home_id="99999999")]
        with patch("scripts.verify_team_mappers.fetch_sources", return_value=(teams, ats)), patch(
            "scripts.verify_team_mappers.fetch_espn_games", return_value=games
        ):
            report = verify(live=True, date="2026-11-13")["scoreboard"]
            self.assertEqual((report["games"], report["d1_games"], report["rows"],
                              report["excluded_non_d1_games"], report["matched_d1_sides"]), (4, 1, 1, 3, 2))
            self.assertEqual(len(report["unregistered_opponents"]), 4)
            for invalid in ([], [{**build_daily_chart_rows([game()], ats)[0], "_home_canonical": None}]):
                with patch("scripts.verify_team_mappers.build_daily_chart_rows", return_value=invalid):
                    with self.assertRaises(ValueError):
                        verify(live=True, date="2026-11-13")


if __name__ == "__main__":
    unittest.main()
