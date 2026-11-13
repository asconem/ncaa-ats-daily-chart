import json
import os
import difflib
from typing import List, Dict, Any, Optional

CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "team_mappings.json")


def load_team_mappings() -> Dict[str, str]:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def match_team_in_ats(
    espn_short_name: str,
    espn_full_name: str,
    ats_data: Dict[str, Dict[str, Any]],
    mappings: Dict[str, str],
) -> Optional[Dict[str, Any]]:
    """
    Matches an ESPN team name to its corresponding TeamRankings entry:
    1. Direct match on short name
    2. Explicit dictionary mapping in config/team_mappings.json
    3. Normalization (State -> St.)
    4. Fuzzy match fallback using difflib
    """
    if not ats_data:
        return None

    # 1. Direct match
    if espn_short_name in ats_data:
        return ats_data[espn_short_name]

    # 2. Config mapping check
    for candidate in (espn_short_name, espn_full_name):
        if candidate in mappings and mappings[candidate] in ats_data:
            return ats_data[mappings[candidate]]

    # 3. Simple State -> St / St. normalization
    if espn_short_name.endswith(" State"):
        for suffix in (" St", " St."):
            st_variant = espn_short_name[:-6] + suffix
            if st_variant in ats_data:
                return ats_data[st_variant]

    # 4. Fuzzy match fallback (high cutoff to avoid matching non-D1 teams)
    choices = list(ats_data.keys())
    matches = difflib.get_close_matches(espn_short_name, choices, n=1, cutoff=0.86)
    if matches:
        return ats_data[matches[0]]

    return None


def format_spread(abbrev: str, spread_val: Optional[float], fallback_raw: str = "") -> str:
    if spread_val is None:
        return fallback_raw or "N/A"
    if spread_val == 0:
        return f"{abbrev} PK"
    sign = "+" if spread_val > 0 else ""
    return f"{abbrev} {sign}{spread_val:.1f}"


def build_daily_chart_rows(
    espn_games: List[Dict[str, Any]],
    ats_data: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Combines ESPN scoreboard games and TeamRankings All-Games ATS trends into the exact
    8-column structure of daily_chart(1).xlsx:
    ['Away', 'Home', 'Market', 'A Cover %', 'H Cover %', 'Avg Conf', 'ATS +/-', 'Time']

    Rules confirmed by user:
    - Market column shows the spread from the perspective of the team with the higher Cover %.
    - Avg Conf = |A Cover % - H Cover %|
    - ATS +/- = The ATS +/- value from TeamRankings for the team displayed in the Market column.
    """
    mappings = load_team_mappings()
    rows = []

    for game in espn_games:
        away_name = game["away_name"]
        home_name = game["home_name"]

        away_ats = match_team_in_ats(away_name, game["away_full_name"], ats_data, mappings)
        home_ats = match_team_in_ats(home_name, game["home_full_name"], ats_data, mappings)

        a_cov = away_ats["cover_pct"] if away_ats else 0.0
        h_cov = home_ats["cover_pct"] if home_ats else 0.0

        a_cov_str = f"{a_cov:.1f}%" if away_ats else "N/A"
        h_cov_str = f"{h_cov:.1f}%" if home_ats else "N/A"

        avg_conf = round(abs(a_cov - h_cov), 1)
        avg_conf_str = f"{avg_conf:.1f}"

        # Determine which team goes into the Market column (team with higher Cover %)
        # If only one team has ATS data (e.g. D1 vs non-D1), pick the D1 team.
        # On an exact tie in Cover %, default to the favorite (or Home if no spread).
        if away_ats and not home_ats:
            target_side = "away"
        elif home_ats and not away_ats:
            target_side = "home"
        elif a_cov > h_cov:
            target_side = "away"
        elif h_cov > a_cov:
            target_side = "home"
        else:
            if game["away_spread"] is not None and game["away_spread"] < 0:
                target_side = "away"
            else:
                target_side = "home"

        if target_side == "away":
            market_str = format_spread(game["away_abbrev"], game["away_spread"], game["raw_odds_details"])
            selected_ats = away_ats
        else:
            market_str = format_spread(game["home_abbrev"], game["home_spread"], game["raw_odds_details"])
            selected_ats = home_ats

        ats_pm_val = selected_ats["ats_plus_minus"] if selected_ats else 0.0
        ats_pm_str = selected_ats["ats_plus_minus_str"] if selected_ats else "0.0"

        rows.append({
            "Away": away_name,
            "Home": home_name,
            "Market": market_str,
            "A Cover %": a_cov_str,
            "H Cover %": h_cov_str,
            "Avg Conf": avg_conf_str,
            "ATS +/-": ats_pm_str,
            "Time": game["time"],
            # Numeric fields for sorting/filtering in the Web UI
            "_a_cov_num": a_cov,
            "_h_cov_num": h_cov,
            "_avg_conf_num": avg_conf,
            "_ats_pm_num": ats_pm_val,
            "_away_matched": away_ats["team_name"] if away_ats else None,
            "_home_matched": home_ats["team_name"] if home_ats else None,
        })

    return rows
