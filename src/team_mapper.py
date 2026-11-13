"""Exact, offline ESPN <-> canonical school <-> TeamRankings resolution."""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Union

REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "d1_teams.json"
ESPN_FIELDS = ("location", "short_display_name", "display_name", "abbreviation")
API_FIELDS = ("location", "shortDisplayName", "displayName", "abbreviation")


@dataclass(frozen=True)
class CanonicalTeam:
    canonical_name: str
    display_name: str
    espn: Dict[str, Any]
    teamrankings: Dict[str, Any]


def insert_unique(index, key, team):
    """Never silently overwrite a different school's identity."""
    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"Empty or invalid identity for {team.canonical_name}")
    if key in index and index[key].canonical_name != team.canonical_name:
        raise ValueError(f"Team identity collision: {key!r}")
    index[key] = team


class TeamMapper:
    def __init__(self, registry_path=REGISTRY_PATH, *, records: Optional[Iterable[dict]] = None):
        if records is None:
            with open(registry_path, encoding="utf-8") as handle:
                records = json.load(handle)
        self.teams = tuple(CanonicalTeam(**record) for record in records)
        self.by_canonical = {}
        self.by_id = {}
        self.by_espn_name = {}
        self.by_ats_name = {}
        slugs = {}
        for team in self.teams:
            if team.canonical_name in self.by_canonical:
                raise ValueError(f"Duplicate canonical team: {team.canonical_name}")
            insert_unique(self.by_canonical, team.canonical_name, team)
            insert_unique(self.by_id, team.espn["id"], team)
            insert_unique(self.by_ats_name, team.teamrankings["name"], team)
            if team.teamrankings.get("url_slug"):
                insert_unique(slugs, team.teamrankings["url_slug"], team)
            for field in ESPN_FIELDS:
                insert_unique(self.by_espn_name, team.espn[field], team)
            for alias in team.espn["aliases"]:
                insert_unique(self.by_espn_name, alias, team)
        # Bare string lookups accept IDs too. Check cross-namespace ambiguity.
        for team in self.teams:
            insert_unique(self.by_espn_name, team.espn["id"], team)

    def resolve_espn_team(self, espn_team_dict_or_name: Union[dict, str]) -> Optional[CanonicalTeam]:
        """Accept an ESPN team, competitor wrapper, game side, or exact string.

        A supplied ID is authoritative: unknown IDs are non-members, even if
        an exhibition opponent shares a D1 abbreviation. Without an ID, only
        registered exact strings are accepted; no edit-distance normalization.
        """
        if isinstance(espn_team_dict_or_name, str):
            return self.by_espn_name.get(espn_team_dict_or_name)
        if not isinstance(espn_team_dict_or_name, dict):
            return None
        data = espn_team_dict_or_name.get("team", espn_team_dict_or_name)
        if not isinstance(data, dict):
            return None
        if data.get("id") not in (None, ""):
            return self.by_id.get(str(data["id"]))
        for field in API_FIELDS + ("short_display_name", "display_name", "alias"):
            value = data.get(field)
            team = self.by_espn_name.get(value) if isinstance(value, str) else None
            if team is not None:
                return team
        return None

    def get_espn_listing(self, canonical_name: str) -> dict:
        """Return registry field names; unknown canonical names raise KeyError."""
        listing = self.by_canonical[canonical_name].espn
        return {**listing, "aliases": list(listing["aliases"])}

    def get_ats_listing(self, canonical_name: str) -> str:
        return self.by_canonical[canonical_name].teamrankings["name"]

    def resolve_ats_team(self, tr_name: str) -> Optional[CanonicalTeam]:
        return self.by_ats_name.get(tr_name)

    def get_ats_stats_for_espn_game_team(self, espn_game_side, ats_data) -> Optional[dict]:
        team = self.resolve_espn_team(espn_game_side)
        return ats_data.get(team.teamrankings["name"]) if team else None


@lru_cache(maxsize=1)
def get_default_mapper() -> TeamMapper:
    return TeamMapper()
