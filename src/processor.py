import json
import os
from typing import List, Dict, Any, Optional

from src.team_mapper import get_default_mapper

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
    """Compatibility wrapper; resolution now uses only the canonical registry.

    The legacy mappings argument remains accepted for existing callers.
    """
    return get_default_mapper().get_ats_stats_for_espn_game_team(
        {"location": espn_short_name, "displayName": espn_full_name}, ats_data
    )


def format_spread(abbrev: str, spread_val: Optional[float], fallback_raw: str = "") -> str:
    if spread_val is None:
        return fallback_raw or "N/A"
    if spread_val == 0:
        return f"{abbrev} PK"
    sign = "+" if spread_val > 0 else ""
    return f"{abbrev} {sign}{spread_val:.1f}"


def grade_market_pick(market_side: str, market_spread: Optional[float],
                      away_score: Optional[int], home_score: Optional[int],
                      is_final: bool) -> Dict[str, Any]:
    if market_spread is None:
        return {"_ats_result": "NO_LINE", "_ats_margin": None}
    if not is_final or away_score is None or home_score is None:
        return {"_ats_result": "PENDING", "_ats_margin": None}
    picked, opponent = (away_score, home_score) if market_side == "away" else (home_score, away_score)
    margin = round(picked - opponent + float(market_spread), 1)
    return {"_ats_result": "WIN" if margin > 0 else "LOSS" if margin < 0 else "PUSH",
            "_ats_margin": margin}


def update_row_scores(row: Dict[str, Any], game: Dict[str, Any]) -> None:
    """Apply one scoreboard observation and grade the row's selected market."""
    is_final = bool(game.get("is_final"))
    away_score = game.get("away_score")
    home_score = game.get("home_score")
    in_progress = not is_final and (
        game.get("status_state") == "in"
        or bool(game.get("in_progress"))
        or (away_score is not None and home_score is not None)
    )
    row.update({"_away_score": away_score, "_home_score": home_score,
                "_is_final": is_final,
                "_status_detail": game.get("status_detail") or ""})
    if in_progress:
        row["_in_progress"] = True
    else:
        row.pop("_in_progress", None)
    row["_score_display"] = (
        f'{row["_away_score"]}-{row["_home_score"]}'
        if row["_is_final"] and row["_away_score"] is not None and row["_home_score"] is not None else ""
    )
    row.update(grade_market_pick(row["_market_side"], row["_market_spread"],
                                row["_away_score"], row["_home_score"], row["_is_final"]))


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
    mapper = get_default_mapper()
    rows = []

    for game in espn_games:
        away_name = game["away_name"]
        home_name = game["home_name"]

        away_side = {"id": game.get("away_id"), "location": away_name,
                     "displayName": game["away_full_name"], "abbreviation": game["away_abbrev"]}
        home_side = {"id": game.get("home_id"), "location": home_name,
                     "displayName": game["home_full_name"], "abbreviation": game["home_abbrev"]}
        away_team = mapper.resolve_espn_team(away_side)
        home_team = mapper.resolve_espn_team(home_side)
        if away_team is None or home_team is None:
            continue
        away_ats = mapper.get_ats_stats_for_espn_game_team(away_side, ats_data)
        home_ats = mapper.get_ats_stats_for_espn_game_team(home_side, ats_data)

        a_cov = away_ats["cover_pct"] if away_ats else 0.0
        h_cov = home_ats["cover_pct"] if home_ats else 0.0

        a_cov_str = f"{a_cov:.1f}%" if away_ats else "N/A"
        h_cov_str = f"{h_cov:.1f}%" if home_ats else "N/A"

        avg_conf = round(abs(a_cov - h_cov), 1)
        avg_conf_str = f"{avg_conf:.1f}"

        # Determine which team goes into the Market column (team with higher Cover %)
        # If only one D1 team has ATS data, pick that team (even at 0.0%).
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
            "Away": away_team.display_name if away_team else away_name,
            "Home": home_team.display_name if home_team else home_name,
            "Market": market_str,
            "A Cover %": a_cov_str,
            "H Cover %": h_cov_str,
            "Avg Conf": avg_conf_str,
            "ATS +/-": ats_pm_str,
            "Time": game["time"],
            "_event_id": game.get("event_id"),
            "_market_side": target_side,
            "_market_team": ((away_team.display_name if away_team else away_name) if target_side == "away"
                             else (home_team.display_name if home_team else home_name)),
            "_market_abbrev": game[f"{target_side}_abbrev"],
            "_market_spread": game.get(f"{target_side}_spread"),
            "_away_spread": game.get("away_spread"),
            "_home_spread": game.get("home_spread"),
            # Numeric fields for sorting/filtering in the Web UI
            "_a_cov_num": a_cov,
            "_h_cov_num": h_cov,
            "_avg_conf_num": avg_conf,
            "_ats_pm_num": ats_pm_val,
            "_away_canonical": away_team.canonical_name if away_team else None,
            "_home_canonical": home_team.canonical_name if home_team else None,
            "_away_matched": away_ats["team_name"] if away_ats else None,
            "_home_matched": home_ats["team_name"] if home_ats else None,
        })
        if game.get("observed"):
            rows[-1].update({
                "_snapshot_at": game["observed"],
                "_snapshot_provider": game.get("provider"),
                "_pregame": bool(game.get("pregame")),
                "_conference": game.get("conference"),
                "_neutral": game.get("neutral"),
            })
            for side, ats in (("away", away_ats), ("home", home_ats)):
                for field in ("price", "open", "open_price"):
                    rows[-1]["_"+side+"_"+field] = game.get(side+"_"+field)
                rows[-1]["_"+side+"_record"] = ats.get("ats_record") if ats else None
                rows[-1]["_"+side+"_pm"] = ats.get("ats_plus_minus") if ats else None
        update_row_scores(rows[-1], game)

    return rows
