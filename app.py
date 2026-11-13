from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Optional
from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from src.espn_scraper import fetch_espn_games
from src.teamrankings_scraper import fetch_teamrankings_ats
from src.processor import build_daily_chart_rows
from src.exporters import generate_excel_bytes, generate_pdf_bytes

app = FastAPI(title="NCAA D1 Men's Basketball Daily ATS Chart")
templates = Jinja2Templates(directory="templates")


@app.get("/", response_class=HTMLResponse)
async def index(request: Request, date: Optional[str] = None):
    if not date:
        date = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    return templates.TemplateResponse("index.html", {"request": request, "selected_date": date})


@app.get("/api/chart")
async def get_chart_data(date: Optional[str] = Query(default=None, description="YYYY-MM-DD")):
    try:
        espn_games = fetch_espn_games(date)
        ats_data = fetch_teamrankings_ats()
        rows = build_daily_chart_rows(espn_games, ats_data)
        return {"date": date, "count": len(rows), "rows": rows}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/export/excel")
async def export_excel(date: Optional[str] = Query(default=None)):
    try:
        espn_games = fetch_espn_games(date)
        ats_data = fetch_teamrankings_ats()
        rows = build_daily_chart_rows(espn_games, ats_data)
        xlsx_bytes = generate_excel_bytes(rows)
        filename = f"daily_chart_{date or 'today'}.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/export/pdf")
async def export_pdf(date: Optional[str] = Query(default=None)):
    try:
        espn_games = fetch_espn_games(date)
        ats_data = fetch_teamrankings_ats()
        rows = build_daily_chart_rows(espn_games, ats_data)
        pdf_bytes = generate_pdf_bytes(rows)
        filename = f"daily_chart_{date or 'today'}.pdf"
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
