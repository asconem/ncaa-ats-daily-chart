#!/usr/bin/env python3
"""Audit registry integrity; optionally verify both sources and a live daily chart."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.build_team_mappers import (
    CONFIG, EXPECTED_COUNT, build_registry, fetch_sources, generate_outputs, load_identities,
)
from src.espn_scraper import fetch_espn_games
from src.processor import build_daily_chart_rows
from src.team_mapper import API_FIELDS, TeamMapper

NON_D1 = ("Viterbo", "Corban", "Mary Baldwin", "Champion Christian", "Kentucky State")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(live=False, date=None):
    mapper = TeamMapper()
    require(len(mapper.teams) == EXPECTED_COUNT, "Incorrect registry count")
    records = json.loads((CONFIG / "d1_teams.json").read_text(encoding="utf-8"))
    for name, expected in generate_outputs(records).items():
        require(json.loads((CONFIG / name).read_text(encoding="utf-8")) == expected,
                f"Stale generated lookup: {name}")
    for team in mapper.teams:
        require(mapper.resolve_espn_team(team.espn["id"]) == team, "ESPN round-trip failed")
        require(mapper.resolve_ats_team(mapper.get_ats_listing(team.canonical_name)) == team,
                "ATS round-trip failed")
    for name in NON_D1:
        require(mapper.resolve_espn_team(name) is None, f"Non-D1 false positive: {name}")
        require(mapper.resolve_espn_team({"location": name}) is None, f"Non-D1 dict matched: {name}")
        require(mapper.resolve_espn_team({"id": "non-d1", "location": name, "abbreviation": "DUKE"}) is None,
                "Unknown ESPN ID fell back to a D1 abbreviation")
    report = {
        "mode": "live" if live else "offline",
        "registry_teams": len(mapper.teams),
        "non_d1_examples_rejected": list(NON_D1),
        "generated_files_consistent": True,
    }
    if live:
        espn, ats = fetch_sources()
        fresh = build_registry(espn, ats, load_identities())
        require(fresh == records, "Live registry differs; run build_team_mappers.py")
        for source in espn:
            team = mapper.resolve_espn_team(source)
            require(team is not None, f"Unmatched ESPN source: {source['id']}")
            for field in API_FIELDS:
                require(mapper.resolve_espn_team({field: source[field]}) == team,
                        f"ESPN {field} mismatch: {source[field]}")
        for source_name in ats:
            require(mapper.resolve_ats_team(source_name) is not None, f"Unmatched ATS: {source_name}")
        report["sources"] = {
            "espn": {"total": len(espn), "matched": len(mapper.by_id), "unmatched": 0, "collisions": 0},
            "teamrankings": {"total": len(ats), "matched": len(mapper.by_ats_name), "unmatched": 0, "collisions": 0},
        }
        date = date or datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        games = fetch_espn_games(date)
        rows = build_daily_chart_rows(games, ats)
        require(len(rows) == len(games), "Lost games in chart")
        unknown = []
        matched_sides = 0
        for game, row in zip(games, rows):
            for side, column in (("away", "A Cover %"), ("home", "H Cover %")):
                team = mapper.resolve_espn_team({"id": game[f"{side}_id"], "location": game[f"{side}_name"]})
                if team is None:
                    require(row[f"_{side}_canonical"] is None and row[column] == "N/A",
                            f"Unknown opponent received ATS data: {game[f'{side}_name']}")
                    unknown.append({"id": game[f"{side}_id"], "name": game[f"{side}_name"]})
                else:
                    require(row[f"_{side}_canonical"] == team.canonical_name, "Incorrect canonical metadata")
                    require(row[f"_{side}_matched"] == team.teamrankings["name"], "Incorrect ATS join")
                    require(row[column] == f"{ats[team.teamrankings['name']]['cover_pct']:.1f}%", "Incorrect cover %")
                    matched_sides += 1
        report["scoreboard"] = {"date": date, "games": len(games), "rows": len(rows),
                                "matched_d1_sides": matched_sides, "unregistered_opponents": unknown}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Fetch both sources and today's scoreboard")
    parser.add_argument("--date", help="YYYY-MM-DD; defaults to today in America/New_York")
    parser.add_argument("--output", type=Path, help="Save the audit report as JSON")
    args = parser.parse_args()
    report = verify(args.live, args.date)
    output = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
