#!/usr/bin/env python3
"""Sync both live sources against reviewed school identities; never guess joins."""

import argparse
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.team_mapper import ESPN_FIELDS, TeamMapper
from src.teamrankings_scraper import TEAMRANKINGS_ATS_URL, parse_teamrankings_ats

ESPN_TEAMS_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/teams?limit=500&groups=50"
EXPECTED_COUNT = 365
CONFIG = ROOT / "config"


def fetch_sources():
    headers = {"User-Agent": "Mozilla/5.0"}
    espn = requests.get(ESPN_TEAMS_URL, headers=headers, timeout=30)
    espn.raise_for_status()
    ats = requests.get(TEAMRANKINGS_ATS_URL, headers=headers, timeout=30)
    ats.raise_for_status()
    return parse_espn_teams(espn.json()), parse_teamrankings_ats(ats.text)


def parse_espn_teams(payload):
    teams = payload["sports"][0]["leagues"][0]["teams"]
    return [entry["team"] for entry in teams]


def load_identities():
    return json.loads((CONFIG / "team_identities.json").read_text(encoding="utf-8"))


def build_registry(espn_teams, ats_data, identities, expected_count=EXPECTED_COUNT):
    if len(espn_teams) != expected_count or len(ats_data) != expected_count:
        raise ValueError(
            f"Expected {expected_count} teams per source; ESPN={len(espn_teams)}, "
            f"TeamRankings={len(ats_data)}. Review membership/source changes before syncing."
        )
    ids = [str(team["id"]) for team in espn_teams]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate ESPN IDs in source")
    if set(ids) != set(identities):
        raise ValueError(
            f"Review identities: new ESPN IDs={sorted(set(ids) - set(identities))}; "
            f"retired IDs={sorted(set(identities) - set(ids))}"
        )
    records = []
    for source in espn_teams:
        team_id = str(source["id"])
        identity = identities[team_id]
        ats_name = identity["ats_name"]
        if ats_name not in ats_data:
            raise ValueError(f"Missing exact ATS listing for {identity['canonical_name']}: {ats_name}")
        records.append({
            "canonical_name": identity["canonical_name"],
            "display_name": source["location"],
            "espn": {
                "id": team_id,
                "location": source["location"],
                "short_display_name": source["shortDisplayName"],
                "display_name": source["displayName"],
                "nickname": source["name"],
                "abbreviation": source["abbreviation"],
                "aliases": sorted(set(identity.get("aliases", []))),
            },
            "teamrankings": {"name": ats_name, "url_slug": ats_data[ats_name]["url_slug"]},
        })
    records.sort(key=lambda team: team["canonical_name"])
    mapper = TeamMapper(records=records)  # validates every ID, name, alias and slug
    if set(mapper.by_ats_name) != set(ats_data):
        raise ValueError(f"Unmapped ATS teams: {sorted(set(ats_data) - set(mapper.by_ats_name))}")
    return records


def generate_outputs(records):
    mapper = TeamMapper(records=records)
    reverse = {}
    compatibility = {}
    for team in mapper.teams:
        for name in [team.espn["id"], *(team.espn[field] for field in ESPN_FIELDS), *team.espn["aliases"]]:
            reverse[name] = team.canonical_name
            if name != team.espn["id"]:
                compatibility[name] = team.teamrankings["name"]
    return {
        "d1_teams.json": records,
        "espn_to_canonical.json": reverse,
        "canonical_to_espn.json": {team.canonical_name: team.espn for team in mapper.teams},
        "canonical_to_ats.json": {team.canonical_name: team.teamrankings["name"] for team in mapper.teams},
        "ats_to_canonical.json": {team.teamrankings["name"]: team.canonical_name for team in mapper.teams},
        "team_mappings.json": compatibility,
    }


def serialize(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare live data with committed outputs without writing")
    parser.add_argument("--espn-json", type=Path, help="Replay a saved ESPN response (requires --ats-html)")
    parser.add_argument("--ats-html", type=Path, help="Replay a saved TeamRankings response (requires --espn-json)")
    args = parser.parse_args()
    if bool(args.espn_json) != bool(args.ats_html):
        parser.error("Supply both --espn-json and --ats-html, or neither for live sync")
    if args.espn_json:
        teams = parse_espn_teams(json.loads(args.espn_json.read_text(encoding="utf-8")))
        ats = parse_teamrankings_ats(args.ats_html.read_text(encoding="utf-8"))
    else:
        teams, ats = fetch_sources()
    records = build_registry(teams, ats, load_identities())
    # Compute and validate all outputs before replacing any files.
    outputs = {name: serialize(data) for name, data in generate_outputs(records).items()}
    changed = []
    for name, content in outputs.items():
        path = CONFIG / name
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            changed.append(name)
    if args.check and changed:
        raise SystemExit(f"Registry needs syncing: {', '.join(changed)}")
    if not args.check:
        for name in changed:
            path = CONFIG / name
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(outputs[name], encoding="utf-8")
            temporary.replace(path)
    print(f"ESPN: {len(teams)}/{EXPECTED_COUNT}; ATS: {len(ats)}/{EXPECTED_COUNT}; "
          "unmatched: 0; duplicate collisions: 0")
    print("Verified" if args.check else f"Generated {len(outputs)} files ({len(changed)} changed)")


if __name__ == "__main__":
    main()
