import requests
from bs4 import BeautifulSoup
from typing import Dict, Any
from urllib.parse import urlparse

TEAMRANKINGS_ATS_URL = "https://www.teamrankings.com/ncb/trends/ats_trends/"


def fetch_teamrankings_ats() -> Dict[str, Dict[str, Any]]:
    """
    Scrapes the main All Games ATS table from:
    https://www.teamrankings.com/ncb/trends/ats_trends/

    Returns a dictionary keyed by TeamRankings team name:
        {
            "Northern Iowa": {
                "team_name": "Northern Iowa",
                "ats_record": "10-8-0",
                "cover_pct": 55.6,       # float (percentage 0-100)
                "cover_pct_str": "55.6%",
                "ats_plus_minus": 2.8,   # float
                "ats_plus_minus_str": "+2.8"
            },
            ...
        }
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    resp = requests.get(TEAMRANKINGS_ATS_URL, headers=headers, timeout=15)
    resp.raise_for_status()

    return parse_teamrankings_ats(resp.text)


def parse_teamrankings_ats(html: str) -> Dict[str, Dict[str, Any]]:
    """Parse the live ATS table, retaining exact source names and link slugs."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="tr-table") or soup.find("table")
    if not table:
        raise RuntimeError("Could not locate the ATS trends table on TeamRankings.")

    ats_data: Dict[str, Dict[str, Any]] = {}
    tbody = table.find("tbody") or table

    for row in tbody.find_all("tr"):
        cols = row.find_all("td")
        if len(cols) < 4:
            continue

        # Column 0: Team Name
        team_link = cols[0].find("a")
        team_name = (team_link.get_text(strip=True) if team_link else cols[0].get_text(strip=True)).strip()
        if not team_name:
            continue
        if team_name in ats_data:
            raise ValueError(f"Duplicate TeamRankings team: {team_name}")
        href = team_link.get("href", "") if team_link else ""
        url_slug = urlparse(href).path.rstrip("/").rsplit("/", 1)[-1] or None

        # Column 1: ATS Record (e.g. "10-8-0")
        ats_record = cols[1].get_text(strip=True)

        # Column 2: Cover % (e.g. "55.6%")
        cover_raw = cols[2].get_text(strip=True).replace("%", "").strip()
        try:
            cover_pct = round(float(cover_raw), 1)
        except ValueError:
            cover_pct = 0.0

        # Column 3: MOV or ATS +/- (Verify column headers dynamically if needed, standard TR ATS table has:
        # Team | ATS Record | Cover % | MOV | ATS +/- )
        # Let's check headers to pick exact index for Cover % and ATS +/-
        ats_pm_raw = cols[-1].get_text(strip=True)
        if len(cols) >= 5:
            # Usually col 2 is Cover %, col 3 is MOV, col 4 is ATS +/-
            ats_pm_raw = cols[4].get_text(strip=True)
        else:
            ats_pm_raw = cols[3].get_text(strip=True)

        try:
            ats_pm = round(float(ats_pm_raw.replace("+", "")), 1)
        except ValueError:
            ats_pm = 0.0

        ats_pm_str = f"+{ats_pm:.1f}" if ats_pm >= 0 else f"{ats_pm:.1f}"

        ats_data[team_name] = {
            "team_name": team_name,
            "url_slug": url_slug,
            "ats_record": ats_record,
            "cover_pct": cover_pct,
            "cover_pct_str": f"{cover_pct:.1f}%",
            "ats_plus_minus": ats_pm,
            "ats_plus_minus_str": ats_pm_str,
        }

    if not ats_data:
        raise RuntimeError("TeamRankings ATS table contains no team rows.")
    return ats_data
