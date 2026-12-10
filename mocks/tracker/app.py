"""Trackline: a mock click-tracking platform.

Every click our comparison sites send to an advertiser goes through the
tracker first. The tracker offers:

  GET /api/clicks?from=YYYY-MM-DD&to=YYYY-MM-DD&page=1    (X-Api-Key header)
      the clicks, with traffic source and Google/Microsoft click IDs
  GET /postback?click_id=...&event=lead|sale|reversal&payout=...&currency=USD&txid=...
      tells the tracker a click converted (or that a conversion was reversed)
  GET /
      a live log of postbacks received, to watch them arrive

Postbacks are idempotent by txid: sending the same one twice is harmless.
"""

import os
import random
from collections import deque
from datetime import date, datetime, time, timedelta, timezone
from html import escape

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse

from mocks import chaos
from mocks.datagen import clickspace

API_KEY = os.environ.get("TRACKER_API_KEY", "tl_demo_key")
PER_PAGE = 2000
MAX_RANGE_DAYS = 60

app = FastAPI(title="Trackline (mock tracker)")
POSTBACKS: dict[str, dict] = {}            # txid -> postback
LOG: deque = deque(maxlen=200)              # newest first, for the page


def _now():
    return datetime.now(timezone.utc)


@app.get("/health")
def health():
    return {"ok": True}


_cache: dict = {}


def _clicks_for(from_: date, to: date) -> list[dict]:
    """All clicks in the range, sorted. Kept for a minute, so paging through
    a big range doesn't rebuild the whole list for every page."""
    key = (from_, to)
    hit = _cache.get(key)
    if hit and _now() - hit[0] < timedelta(minutes=1):
        return hit[1]
    start = datetime.combine(from_, time(0), tzinfo=timezone.utc)
    end = min(datetime.combine(to + timedelta(days=1), time(0), tzinfo=timezone.utc), _now())
    clicks = sorted((c for brand in clickspace.CLICKS_PER_DAY
                     for c in clickspace.clicks_between(brand, start, end)),
                    key=lambda c: (c["clicked_at"], c["click_id"]))
    _cache.clear()
    _cache[key] = (_now(), clicks)
    return clicks


@app.get("/api/clicks")
def clicks(from_: date = Query(alias="from"), to: date = Query(),
           page: int = Query(1, ge=1), x_api_key: str | None = Header(default=None)):
    if x_api_key != API_KEY:
        raise HTTPException(401, detail={"error": "invalid_api_key"})
    if from_ > to or (to - from_).days + 1 > MAX_RANGE_DAYS:
        raise HTTPException(400, detail={"error": f"max range is {MAX_RANGE_DAYS} days"})
    if chaos.chance(0.05):
        return JSONResponse({"error": "temporarily_unavailable"}, status_code=503)

    everything = _clicks_for(from_, to)
    chunk = everything[(page - 1) * PER_PAGE: page * PER_PAGE]
    return {
        "data": [{**c, "clicked_at": c["clicked_at"].isoformat()} for c in chunk],
        "page": page,
        "total": len(everything),
        "next_page": page + 1 if page * PER_PAGE < len(everything) else None,
    }


@app.get("/postback")
def postback(click_id: str, event: str, txid: str, payout: float = 0.0,
             currency: str = "USD"):
    if chaos.chance(0.05):
        return JSONResponse({"status": "error", "error": "temporarily_unavailable"},
                            status_code=503)
    if event not in ("lead", "sale", "reversal"):
        raise HTTPException(400, detail={"status": "rejected", "error": "unknown event"})
    record = {"received_at": _now(), "txid": txid, "click_id": click_id,
              "event": event, "payout": payout, "currency": currency}
    if not clickspace.is_known(click_id):
        LOG.appendleft({**record, "result": "unknown click"})
        return JSONResponse({"status": "rejected", "error": "unknown_click"},
                            status_code=404)
    if txid in POSTBACKS:
        LOG.appendleft({**record, "result": "duplicate"})
        return {"status": "duplicate"}
    POSTBACKS[txid] = record
    LOG.appendleft({**record, "result": "recorded"})
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def home():
    today = datetime.combine(_now().date(), time(0), tzinfo=timezone.utc)
    clicks_today = {b: len(clickspace.clicks_between(b, today, _now()))
                    for b in clickspace.CLICKS_PER_DAY}
    by_event = {e: sum(1 for p in POSTBACKS.values() if p["event"] == e)
                for e in ("lead", "sale", "reversal")}
    rows = "".join(
        f"<tr class='{escape(p['result'].replace(' ', '-'))}'>"
        f"<td>{p['received_at']:%H:%M:%S}</td><td>{escape(p['event'])}</td>"
        f"<td><code>{escape(p['click_id'])}</code></td><td>{p['payout']:.2f} {escape(p['currency'])}</td>"
        f"<td><code>{escape(p['txid'])}</code></td><td>{escape(p['result'])}</td></tr>"
        for p in LOG)
    brands = "".join(f"<tr><td>{escape(b)}</td><td>{n}</td></tr>"
                     for b, n in clicks_today.items())
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="refresh" content="10"><title>Trackline</title>
<style>
 body{{font-family:system-ui,sans-serif;margin:0;background:#f5f7f6;color:#1d2b24}}
 header{{background:#0f766e;color:#fff;padding:14px 24px;font-weight:600}}
 main{{padding:24px;display:grid;grid-template-columns:260px 1fr;gap:24px}}
 .card{{background:#fff;border-radius:10px;padding:16px;box-shadow:0 1px 4px rgba(0,0,0,.06)}}
 table{{border-collapse:collapse;width:100%;font-size:13px}}
 td,th{{padding:6px 8px;border-bottom:1px solid #eef1ef;text-align:left;white-space:nowrap}}
 .unknown-click td{{color:#b42318}} .duplicate td{{color:#8a8f8c}}
 .stat{{font-size:28px;font-weight:600}}
</style></head><body><header>Trackline · click tracking</header><main>
<div><div class="card"><div>Postbacks recorded</div><div class="stat">{len(POSTBACKS)}</div>
<div>{by_event['lead']} leads · {by_event['sale']} sales · {by_event['reversal']} reversals</div></div>
<div class="card" style="margin-top:16px"><b>Clicks today (UTC)</b><table>{brands}</table></div></div>
<div class="card"><b>Latest postbacks</b> <small>(refreshes every 10 s)</small>
<table><tr><th>Time (UTC)</th><th>Event</th><th>Click ID</th><th>Payout</th><th>Transaction</th><th>Result</th></tr>
{rows or '<tr><td colspan=6>None yet.</td></tr>'}</table></div>
</main></body></html>"""
