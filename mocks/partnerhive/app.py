"""Partnerhive: a mock affiliate network portal.

A deliberately simple, server-rendered site: log in, pick a date range,
view a table, export CSV. Reports are always in UTC.
"""

import asyncio
import csv
import io
import os
import random
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from mocks import chaos
from mocks.world_clock import lifespan
from mocks.datagen.partnerhive import COLUMNS, generate, tick

USERNAME = os.environ.get("PARTNERHIVE_USERNAME", "demo")
PASSWORD = os.environ.get("PARTNERHIVE_PASSWORD", "demo")
MAX_RANGE_DAYS = 31

CONVERSIONS = generate()
app = FastAPI(title="Partnerhive (mock)", lifespan=lifespan(CONVERSIONS, tick, "partnerhive"))
app.add_middleware(
    SessionMiddleware,
    secret_key=os.environ.get("SESSION_SECRET", "partnerhive-dev-secret"),
)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

# Generated once at startup. Stage 5 adds a "world clock" that keeps
# adding new conversions while the system runs.
ADVERTISERS = sorted({row["Advertiser"] for row in CONVERSIONS})


OUTAGE_PAGE = """<!doctype html><html><body>
<h1 id="service-error">503 Service temporarily unavailable</h1>
<p>Partnerhive reporting is under heavy load. Please try again shortly.</p>
</body></html>"""


@app.middleware("http")
async def misbehave(request: Request, call_next):
    """Report pages are sometimes very slow, sometimes down for a moment."""
    if chaos.enabled() and request.url.path == "/reports":
        if chaos.chance(0.08):
            await asyncio.sleep(45)  # longer than a sensible client timeout
        elif chaos.chance(0.08):
            return HTMLResponse(OUTAGE_PAGE, status_code=503)
        else:
            await asyncio.sleep(random.uniform(0.2, 2.0))
    return await call_next(request)


def _logged_in(request: Request) -> bool:
    return request.session.get("user") == USERNAME


def _parse_range(start: str | None, end: str | None):
    """Return (start, end, error). Defaults to the last 7 days."""
    today = date.today()
    try:
        end_d = date.fromisoformat(end) if end else today
        start_d = date.fromisoformat(start) if start else end_d - timedelta(days=6)
    except ValueError:
        return None, None, "Dates must be in YYYY-MM-DD format."
    if start_d > end_d:
        return None, None, "Start date must be before end date."
    if (end_d - start_d).days + 1 > MAX_RANGE_DAYS:
        return None, None, f"Date range cannot exceed {MAX_RANGE_DAYS} days."
    return start_d, end_d, None


def _filter(start_d, end_d, advertiser):
    return [
        row for row in CONVERSIONS
        if start_d <= row["_when"].date() <= end_d
        and (not advertiser or row["Advertiser"] == advertiser)
    ]


@app.get("/")
def root():
    return RedirectResponse("/reports", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": None})


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    if username == USERNAME and password == PASSWORD:
        request.session["user"] = username
        return RedirectResponse("/reports", status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"error": "Invalid username or password."},
        status_code=401,
    )


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/reports", response_class=HTMLResponse)
def reports(request: Request, start: str | None = None, end: str | None = None,
            advertiser: str | None = None):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    start_d, end_d, error = _parse_range(start, end)
    rows = [] if error else _filter(start_d, end_d, advertiser)
    return templates.TemplateResponse(request, "reports.html", {
        "error": error,
        "rows": rows,
        "columns": COLUMNS,
        "advertisers": ADVERTISERS,
        "selected": advertiser or "",
        "start": start_d.isoformat() if start_d else start,
        "end": end_d.isoformat() if end_d else end,
    })


@app.get("/reports/export")
def export(request: Request, start: str | None = None, end: str | None = None,
           advertiser: str | None = None):
    if not _logged_in(request):
        return RedirectResponse("/login", status_code=303)
    start_d, end_d, error = _parse_range(start, end)
    if error:
        return Response(error, status_code=400)

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(_filter(start_d, end_d, advertiser))

    filename = f"partnerhive_conversions_{start_d}_{end_d}.csv"
    return Response(
        buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
