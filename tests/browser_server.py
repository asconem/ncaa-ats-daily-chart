"""Run the real FastAPI app with offline upstreams and disposable archive storage.

From the repository root: .venv/bin/python -m tests.browser_server
"""
import tempfile
import time
from unittest.mock import patch

import uvicorn

import app
from src.archive import ArchiveStore
from src.processor import build_daily_chart_rows
from tests.test_app import SAMPLE_ATS, SAMPLE_GAMES


def games_for_date(date):
    # Delay makes loading transitions observable without intercepting browser APIs.
    time.sleep(0.2)
    games = [
        {**SAMPLE_GAMES[0], "event_id": "uconn-duke"},
        {**SAMPLE_GAMES[0], "event_id": "duke-kansas",
         "away_id": "150", "away_name": "Duke", "away_full_name": "Duke Blue Devils",
         "away_abbrev": "DUKE", "home_id": "2305", "home_name": "Kansas",
         "home_full_name": "Kansas Jayhawks", "home_abbrev": "KU"},
    ]
    if date == "2026-11-12":
        games = [{**games[0], "is_final": True, "away_score": 71,
                  "home_score": 74, "status_detail": "Final"}]
    elif date == "2026-11-15":
        games = [{**games[0], "event_id": f"time-{i}", "time": tipoff}
                 for i, tipoff in enumerate(
                     ["10:00 PM", "TBD", "1:00 PM", "11:00 AM", "12:00 PM", "1:00 PM"])]
    return games


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ats-browser-") as directory:
        store = ArchiveStore(directory, github_token="")
        store.save_day("2026-11-12", build_daily_chart_rows(games_for_date("2026-11-12"), SAMPLE_ATS))
        with patch.object(app, "archive_store", store), \
             patch.object(app, "fetch_espn_games", side_effect=games_for_date), \
             patch.object(app, "fetch_teamrankings_ats", return_value=SAMPLE_ATS):
            uvicorn.run(app.app, host="127.0.0.1", port=8765)
