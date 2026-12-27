from datetime import date as date_cls, datetime, timedelta
from typing import Optional
from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from src.espn_scraper import fetch_espn_games
from src.teamrankings_scraper import fetch_teamrankings_ats
from src.processor import build_daily_chart_rows
from src.research import PUBLIC_PATTERNS
from src.shortlist import slate_report
from src.exporters import generate_excel_bytes, generate_pdf_bytes
from src.archive import ArchiveStore, compute_day_summary, eastern_tz, today_eastern, validate_date

app = FastAPI(title="NCAA D1 Men's Basketball Daily ATS Chart")
templates = Jinja2Templates(directory="templates")
archive_store = ArchiveStore()


def selected_date(value):
    try:
        return validate_date(value or today_eastern())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def merged_chart(date, observations=None):
    # Finished dates already contain the correct pregame inputs. Reopening
    # them should not depend on today's TeamRankings feed.
    if date < today_eastern():
        saved = archive_store.load_day(date)
        if saved and saved["rows"] and all(r.get("_is_final") for r in saved["rows"]):
            return saved["rows"]
    games = fetch_espn_games(date)
    if observations is not None:
        observations.extend(games)
    ats_data = fetch_teamrankings_ats() if games else {}
    return archive_store.merge_and_save_day(date, build_daily_chart_rows(games, ats_data))


def chart_response(date, rows, games):
    return {"date": date, "count": len(rows), "summary": compute_day_summary(rows), "rows": rows,
            **slate_report(archive_store, date, rows, today_eastern(), games)}


def needs_pregame_ats(date, archived, fresh_rows):
    if archived is None:
        return True
    if date < today_eastern():
        return False
    old_rows = archived["rows"]
    if any(r.get("_market_spread") is None and not r.get("_is_final") for r in old_rows):
        return True
    # Match ArchiveStore's identity rules: known IDs take precedence over names.
    def already_archived(fresh):
        for old in old_rows:
            if fresh.get("_event_id") and old.get("_event_id"):
                if str(fresh["_event_id"]) == str(old["_event_id"]):
                    return True
            elif (fresh["Away"], fresh["Home"]) == (old["Away"], old["Home"]):
                return True
        return False
    return any(not already_archived(row) for row in fresh_rows)


def finalize_previous_day(today_str: str) -> None:
    yesterday = (date_cls.fromisoformat(today_str) - timedelta(days=1)).isoformat()
    archived_yesterday = archive_store.load_day(yesterday)
    if not archived_yesterday or not any(not r.get("_is_final") for r in archived_yesterday["rows"]):
        return
    yesterday_games = fetch_espn_games(yesterday)
    yesterday_rows = build_daily_chart_rows(yesterday_games, {})
    archive_store.merge_and_save_day(
        yesterday, yesterday_rows, scores_only=True, archived=archived_yesterday)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, date: Optional[str] = None):
    if not date:
        date = datetime.now(eastern_tz()).strftime("%Y-%m-%d")
    return templates.TemplateResponse(request, "index.html", {"selected_date": date})


@app.get("/api/chart")
async def get_chart_data(date: Optional[str] = Query(default=None, description="YYYY-MM-DD")):
    date = selected_date(date)
    try:
        games = []
        rows = merged_chart(date, games)
        return chart_response(date, rows, games)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/sync-scores")
async def sync_scores(date: Optional[str] = Query(default=None)):
    is_default_date = date is None
    date = selected_date(date)
    try:
        if is_default_date:
            finalize_previous_day(date)
        archived = archive_store.load_day(date)
        games = fetch_espn_games(date)
        # Building with empty ATS data still resolves identities and excludes non-D1 games.
        fresh_rows = build_daily_chart_rows(games, {})
        needs_ats = needs_pregame_ats(date, archived, fresh_rows)
        if needs_ats and fresh_rows:
            fresh_rows = build_daily_chart_rows(games, fetch_teamrankings_ats())
        rows = archive_store.merge_and_save_day(
            date, fresh_rows, scores_only=not needs_ats, archived=archived)
        return chart_response(date, rows, games)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/archive")
async def get_archive():
    try:
        analysis = archive_store.compute_archive_analysis()
        # Keep secondary rules and warning benchmarks in the offline audit.
        analysis["theories"] = [t for t in analysis["theories"] if t["active"]]
        analysis["frozen_patterns"] = {
            name: rule for name, rule in analysis["frozen_patterns"].items()
            if name in PUBLIC_PATTERNS
        }
        return {"dates": analysis["history"], "analysis": analysis}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/export/excel")
async def export_excel(date: Optional[str] = Query(default=None)):
    filename = f"daily_chart_{date or 'today'}.xlsx"
    date = selected_date(date)
    try:
        rows = merged_chart(date)
        xlsx_bytes = generate_excel_bytes(rows)
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/export/pdf")
async def export_pdf(date: Optional[str] = Query(default=None)):
    filename = f"daily_chart_{date or 'today'}.pdf"
    date = selected_date(date)
    try:
        rows = merged_chart(date)
        pdf_bytes = generate_pdf_bytes(rows)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
