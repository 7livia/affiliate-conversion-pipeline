"""Referra: a mock affiliate portal built as a JavaScript single-page app.

What makes it harder to scrape than Partnerhive:
- the page arrives empty; JavaScript fetches the data after a delay
- results are split over pages with a "Next" button, and there's no export
- times are shown in the account's timezone setting, without an offset
- elements have no stable IDs, only classes and visible text
"""

import asyncio
import os
import random
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from mocks import chaos
from mocks.world_clock import lifespan
from mocks.datagen.referra import generate, tick

EMAIL = os.environ.get("REFERRA_EMAIL", "demo@example.com")
PASSWORD = os.environ.get("REFERRA_PASSWORD", "demo")
DEFAULT_TZ = "America/Chicago"
TIMEZONES = ["America/Chicago", "America/New_York", "Europe/London", "UTC"]
PAGE_SIZE = 25
MAX_RANGE_DAYS = 31
SYMBOLS = {"GBP": "£", "USD": "$", "EUR": "€"}
# REFERRA_LAYOUT=v2 simulates Referra redesigning its table: a column is
# renamed, which a careless scraper would silently get wrong.
LAYOUT = os.environ.get("REFERRA_LAYOUT", "v1")

STATIC = Path(__file__).parent / "static"
CONVERSIONS = generate()
app = FastAPI(title="Referra (mock)", lifespan=lifespan(CONVERSIONS, tick, "referra"))
app.add_middleware(SessionMiddleware,
                   secret_key=os.environ.get("SESSION_SECRET", "referra-dev-secret"))

# Account settings live in the mock server's memory (one demo account).
ACCOUNT = {"timezone": os.environ.get("REFERRA_TIMEZONE", DEFAULT_TZ)}


def _require_login(request: Request):
    if request.session.get("user") != EMAIL:
        raise HTTPException(401, detail="Not signed in")


def _money(amount, currency):
    return f"{SYMBOLS[currency]}{amount}" if amount is not None else "—"


# ---------- pages (static HTML; JavaScript does the rest) ----------

@app.get("/")
def root():
    return RedirectResponse("/app/reports")


@app.get("/login")
def login_page():
    return FileResponse(STATIC / "login.html")


@app.get("/app/{page}")
def app_page(page: str, request: Request):
    if request.session.get("user") != EMAIL:
        return RedirectResponse("/login")
    return FileResponse(STATIC / "app.html")


@app.get("/health")
def health():
    return {"ok": True}


# ---------- JSON API used by the page's JavaScript ----------

class Login(BaseModel):
    email: str
    password: str


@app.post("/api/login")
def api_login(body: Login, request: Request):
    if body.email != EMAIL or body.password != PASSWORD:
        raise HTTPException(401, detail="Incorrect email or password")
    request.session["user"] = EMAIL
    # Sometimes this session will expire after a few more data requests,
    # like a portal that signs you out in the middle of your work.
    request.session["calls_left"] = (random.randint(3, 6)
                                     if chaos.chance(0.35) else None)
    return {"ok": True}


@app.post("/api/logout")
def api_logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/account")
def api_account(request: Request):
    _require_login(request)
    return {"email": EMAIL, "timezone": ACCOUNT["timezone"], "timezones": TIMEZONES}


class Settings(BaseModel):
    timezone: str


@app.post("/api/account")
def api_update_account(body: Settings, request: Request):
    _require_login(request)
    if body.timezone not in TIMEZONES:
        raise HTTPException(400, detail="Unknown timezone")
    ACCOUNT["timezone"] = body.timezone
    return {"ok": True}


@app.get("/api/transactions")
async def api_transactions(request: Request, start: date, end: date, page: int = 1):
    _require_login(request)
    calls_left = request.session.get("calls_left")
    if calls_left is not None:
        if calls_left <= 0:
            request.session.clear()
            raise HTTPException(401, detail="Your session has expired")
        request.session["calls_left"] = calls_left - 1
    if start > end or (end - start).days + 1 > MAX_RANGE_DAYS:
        raise HTTPException(400, detail=f"Choose a range of up to {MAX_RANGE_DAYS} days")

    # A slow backend, as real portals often are.
    await asyncio.sleep(random.uniform(0.8, 2.0))

    tz = ZoneInfo(ACCOUNT["timezone"])
    lo = datetime.combine(start, time(0, 0), tzinfo=tz)
    hi = datetime.combine(end + timedelta(days=1), time(0, 0), tzinfo=tz)
    matching = [r for r in CONVERSIONS if lo <= r["when"] < hi]
    pages = max(1, -(-len(matching) // PAGE_SIZE))
    page = min(max(page, 1), pages)
    chunk = matching[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]

    return {
        "layout": LAYOUT,
        "page": page,
        "pages": pages,
        "total": len(matching),
        "rows": [{
            "ref": r["ref"],
            # Local time in the account timezone, no offset, UK-style date.
            "time": r["when"].astimezone(tz).strftime("%d/%m/%Y %H:%M"),
            "merchant": r["merchant"],
            "action": r["action"],
            "sub_id": r["sub_id"] or "—",
            "status": r["status"],
            "commission": _money(r["commission"], r["currency"]),
            "order_value": _money(r["order_value"], r["currency"]),
            "customer": r["customer"] or "—",
        } for r in chunk],
    }
