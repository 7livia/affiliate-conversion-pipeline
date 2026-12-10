"""Clickwell: a mock affiliate network with an API and no website.

GET /v1/conversions?from=YYYY-MM-DD&to=YYYY-MM-DD&page=1&per_page=100
Header: X-Api-Key: <key>

Dates are interpreted in the account timezone (America/New_York), and
results are paginated, so a client has to follow next_page.
"""

import os
import time as clock
from datetime import date, datetime, time, timedelta

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from mocks import chaos

from mocks.world_clock import lifespan
from mocks.datagen.clickwell import ACCOUNT_TZ, generate, tick

API_KEY = os.environ.get("CLICKWELL_API_KEY", "cw_demo_key")
MAX_RANGE_DAYS = 31
MAX_PER_PAGE = 50

CONVERSIONS = generate()
app = FastAPI(title="Clickwell API (mock)", lifespan=lifespan(CONVERSIONS, tick, "clickwell"))

# Rate limit: at most one request every RATE_SECONDS per API key.
RATE_SECONDS = 2.0
_last_request = {}


def _public(row):
    return {k: v for k, v in row.items() if not k.startswith("_")}


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/v1/conversions")
def conversions(
    from_: date = Query(alias="from"),
    to: date = Query(),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1),
    x_api_key: str | None = Header(default=None),
):
    if x_api_key != API_KEY:
        raise HTTPException(401, detail={"error": "invalid_api_key"})
    if chaos.enabled():
        now = clock.monotonic()
        waited = now - _last_request.get(x_api_key, 0.0)
        if waited < RATE_SECONDS:
            retry_after = max(1, round(RATE_SECONDS - waited + 0.5))
            return JSONResponse({"error": "rate_limited"}, status_code=429,
                                headers={"Retry-After": str(retry_after)})
        _last_request[x_api_key] = now
        if chaos.chance(0.1):
            return JSONResponse({"error": "internal_error"}, status_code=500)
    if from_ > to:
        raise HTTPException(400, detail={"error": "from must be before to"})
    if (to - from_).days + 1 > MAX_RANGE_DAYS:
        raise HTTPException(400, detail={"error": f"max range is {MAX_RANGE_DAYS} days"})
    per_page = min(per_page, MAX_PER_PAGE)

    start = datetime.combine(from_, time(0, 0), tzinfo=ACCOUNT_TZ)
    end = datetime.combine(to + timedelta(days=1), time(0, 0), tzinfo=ACCOUNT_TZ)
    matching = [r for r in CONVERSIONS if start <= r["_when"] < end]

    first = (page - 1) * per_page
    items = matching[first:first + per_page]
    has_more = first + per_page < len(matching)
    return {
        "data": [_public(r) for r in items],
        "page": page,
        "per_page": per_page,
        "total": len(matching),
        "next_page": page + 1 if has_more else None,
    }
