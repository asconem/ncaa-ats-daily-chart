import requests
import re
from datetime import datetime, timezone
from src.markets import line, price
from typing import List, Dict, Any, Optional

from src.archive import eastern_tz

ESPN_SCOREBOARD_API = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard"


def spread_quotes(book, side, snapshot):
    """On a pregame scoreboard ESPN's 'close' field means the current quote."""
    market = ((book.get("pointSpread") or {}).get(side) or {})
    opening = market.get("open") or {}
    current = market.get("close") or {}
    try:
        initial = line(opening.get("line"))
        initial_price = price(opening.get("odds"))
    except (TypeError, ValueError):
        initial = initial_price = None
    try:
        juice = price((book.get(side+"TeamOdds") or {}).get("spreadOdds"))
        if juice is None and snapshot is not None and line(current.get("line")) == snapshot:
            juice = price(current.get("odds"))
    except (TypeError, ValueError):
        juice = None
    return {side+"_open": initial, side+"_open_price": initial_price, side+"_price": juice}


def parse_spread_from_odds(odds_list: List[Dict[str, Any]], away_abbrev: str, home_abbrev: str) -> Dict[str, Any]:
    """
    Extracts the favorite abbreviation and numerical spread from ESPN's odds array.
    Returns:
        {
            "raw_details": str (e.g. "UNH -3.5" or "EVEN" or ""),
            "home_spread": Optional[float],
            "away_spread": Optional[float]
        }
    """
    if not odds_list:
        return {"raw_details": "", "home_spread": None, "away_spread": None}

    odds = odds_list[0] or {}
    details = (odds.get("details") or "").strip()
    spread_val = odds.get("spread")

    # Handle PK / EVEN lines
    if details.upper() in ("EVEN", "PK", "PICK"):
        return {"raw_details": "PK", "home_spread": 0.0, "away_spread": 0.0}

    # Try parsing details like "UNH -3.5" or "MEM +7.5"
    match = re.match(r"^([A-Za-z0-9&-]+)\s*([+-]?\d+(?:\.\d+)?)$", details)
    if match:
        team_abbr = match.group(1).upper()
        line_num = float(match.group(2))
        if team_abbr == home_abbrev.upper():
            return {
                "raw_details": details,
                "home_spread": line_num,
                "away_spread": -line_num if line_num != 0 else 0.0,
            }
        elif team_abbr == away_abbrev.upper():
            return {
                "raw_details": details,
                "away_spread": line_num,
                "home_spread": -line_num if line_num != 0 else 0.0,
            }

    # Check homeTeamOdds / awayTeamOdds fallback if present
    home_odds = odds.get("homeTeamOdds") or {}
    away_odds = odds.get("awayTeamOdds") or {}
    if "spreadOdds" in home_odds or "favorite" in home_odds:
        if spread_val is not None:
            try:
                s_float = abs(float(spread_val))
                if home_odds.get("favorite"):
                    return {"raw_details": details, "home_spread": -s_float, "away_spread": s_float}
                elif away_odds.get("favorite"):
                    return {"raw_details": details, "away_spread": -s_float, "home_spread": s_float}
            except (ValueError, TypeError):
                pass

    return {"raw_details": details, "home_spread": None, "away_spread": None}


def fetch_espn_games(date_str: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Fetches NCAA Division I Men's Basketball games (group=50) from ESPN for a given YYYYMMDD date.
    Converts game times to US/Eastern formatted like '7:00 PM'.
    """
    if not date_str:
        date_str = datetime.now(eastern_tz()).strftime("%Y%m%d")
    else:
        date_str = date_str.replace("-", "")

    params = {
        "groups": "50",
        "limit": "300",
        "dates": date_str,
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    }

    resp = requests.get(ESPN_SCOREBOARD_API, params=params, headers=headers, timeout=15)
    resp.raise_for_status()
    data = resp.json()

    observed = datetime.now(timezone.utc)
    events = data.get("events", [])
    games = []

    for event in events:
        competitions = event.get("competitions", [])
        if not competitions:
            continue
        comp = competitions[0]
        competitors = comp.get("competitors", [])
        if len(competitors) < 2:
            continue

        away_comp = next((c for c in competitors if c.get("homeAway") == "away"), competitors[0])
        home_comp = next((c for c in competitors if c.get("homeAway") == "home"), competitors[1])

        away_team = away_comp.get("team", {})
        home_team = home_comp.get("team", {})

        # shortDisplayName or location matches the clean names in daily_chart(1).xlsx (e.g., "Northern Iowa", "UIC")
        away_name = away_team.get("location") or away_team.get("shortDisplayName") or away_team.get("displayName", "Unknown")
        home_name = home_team.get("location") or home_team.get("shortDisplayName") or home_team.get("displayName", "Unknown")

        away_abbrev = away_team.get("abbreviation", "")
        home_abbrev = home_team.get("abbreviation", "")

        # Parse start time in Eastern Time
        raw_date = comp.get("date") or event.get("date")
        et_tz = eastern_tz()
        dt_sort = datetime.max.replace(tzinfo=et_tz)
        time_display = "TBD"
        if raw_date:
            try:
                dt_utc = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                dt_et = dt_utc.astimezone(et_tz)
                dt_sort = dt_et
                time_display = dt_et.strftime("%I:%M %p").lstrip("0")
            except Exception:
                pass

        odds_info = parse_spread_from_odds(comp.get("odds", []), away_abbrev, home_abbrev)
        status_type = (comp.get("status") or {}).get("type") or {}
        state = status_type.get("state", "")
        is_final = bool(status_type.get("completed"))

        def score(competitor):
            value = competitor.get("score")
            if (is_final or state == "in") and re.fullmatch(r"[0-9]+", str(value)):
                return int(value)
            return None

        book = (comp.get("odds") or [{}])[0] or {}
        games.append({
            "pregame": state == "pre" and raw_date and observed < dt_sort and dt_sort.year < 9999,
            "observed": observed.isoformat(),
            "provider": (book.get("provider") or {}).get("name"),
            "conference": comp.get("conferenceCompetition"),
            "neutral": comp.get("neutralSite"),
            **spread_quotes(book, "away", odds_info["away_spread"]),
            **spread_quotes(book, "home", odds_info["home_spread"]),
            "event_id": event.get("id"),
            "status_name": status_type.get("name", ""),
            "status_state": state,
            "status_detail": status_type.get("detail", ""),
            "is_final": is_final,
            "away_score": score(away_comp),
            "home_score": score(home_comp),
            "away_id": away_team.get("id"),
            "home_id": home_team.get("id"),
            "away_name": away_name,
            "away_full_name": away_team.get("displayName", away_name),
            "away_abbrev": away_abbrev,
            "home_name": home_name,
            "home_full_name": home_team.get("displayName", home_name),
            "home_abbrev": home_abbrev,
            "away_spread": odds_info["away_spread"],
            "home_spread": odds_info["home_spread"],
            "raw_odds_details": odds_info["raw_details"],
            "time": time_display,
            "sort_timestamp": dt_sort.timestamp(),
        })

    # Sort chronologically by game time
    games.sort(key=lambda g: g["sort_timestamp"])
    return games
