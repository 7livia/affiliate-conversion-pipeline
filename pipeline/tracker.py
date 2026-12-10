"""The tracker side of the pipeline: collecting clicks and sending postbacks.

Clicks: every click our sites sent to an advertiser, pulled from the
tracker's API. Joining them to conversions tells us which traffic source a
conversion came from, and which conversions the tracker has never heard of.

Postbacks: when a conversion is paid, we tell the tracker ("this click
converted"); if it's later reversed, we tell it that too. Postbacks are
planned from the conversions table and sent with retries, so a tracker
outage delays them but never loses them, and a resend is harmless because
the tracker de-duplicates by transaction ID.
"""

import logging
import os
import time
from datetime import date, datetime, timedelta, timezone

import httpx
from sqlalchemy import or_, select

from pipeline.db import Click, Conversion, Postback, Run
from pipeline.errors import PermanentError, TemporaryError
from pipeline.ingest import _warn_if_failing
from pipeline.retry import RetriesExhausted, with_retries

log = logging.getLogger("tracker")

SOURCE = "tracker"
BACKFILL_DAYS = 45            # first collection: enough history to match conversions
REFRESH_DAYS = 3              # later collections: recent clicks only
POSTBACK_MAX_AGE = timedelta(days=30)   # older conversions aren't sent
RETRY_MINUTES = [1, 5, 15, 60, 180]
MAX_ATTEMPTS = len(RETRY_MINUTES) + 1
BATCH = 500
TIMEOUT = 10
CLICKS_TIMEOUT = 60      # a page of clicks is bigger than a postback


def configured() -> bool:
    return bool(os.environ.get("TRACKER_URL"))


def _client(client=None, timeout=TIMEOUT):
    if client is not None:
        return client
    return httpx.Client(base_url=os.environ["TRACKER_URL"], timeout=timeout,
                        headers={"X-Api-Key": os.environ.get("TRACKER_API_KEY", "")})


def _now():
    return datetime.now(timezone.utc)


# ---------- clicks ----------

PAGE_ATTEMPTS = 5


def _get_page(client, params, sleep) -> dict:
    """One page of clicks. Retried on its own, so a hiccup on page 40 of 57
    doesn't throw away the first 39 (this used to make backfills fail)."""
    for attempt in range(1, PAGE_ATTEMPTS + 1):
        try:
            r = client.get("/api/clicks", params=params)
            code = r.status_code
        except httpx.TransportError as exc:
            code, reason = None, f"unreachable: {exc}"
        if code == 200:
            return r.json()
        if code in (401, 403):
            raise PermanentError(f"Tracker API key rejected ({code})")
        if code is not None and code < 500:
            raise PermanentError(f"Tracker returned {code}: {r.text[:200]}")
        if code is not None:
            reason = f"returned {code}"
        if attempt < PAGE_ATTEMPTS:
            sleep(min(30, 2 ** attempt))
    raise TemporaryError(f"Tracker page {params['page']} failed {PAGE_ATTEMPTS} times ({reason})")


def _fetch_clicks(client, start: date, end: date, sleep=time.sleep) -> list[dict]:
    out, page = [], 1
    while page is not None:
        body = _get_page(client, {"from": start.isoformat(), "to": end.isoformat(),
                                  "page": page}, sleep)
        out.extend(body["data"])
        page = body.get("next_page")
    return out


MAX_DAYS = 60                # the tracker's API limit per request


def collect_clicks(session_factory, client=None, sleep=time.sleep,
                   days: int | None = None) -> int:
    """Pull recent clicks into the `clicks` table; return the run's id.
    `days` overrides the usual range (capped at the tracker's 60)."""
    with session_factory() as session:
        run = Run(source=SOURCE, status="running")
        session.add(run)
        has_clicks = session.scalar(select(Click.click_id).limit(1)) is not None
        session.commit()
        run_id = run.id

    today = _now().date()
    span = min(days, MAX_DAYS) if days else (REFRESH_DAYS if has_clicks else BACKFILL_DAYS)
    start = today - timedelta(days=span)
    attempts = None
    try:
        with _client(client, timeout=CLICKS_TIMEOUT) as c:
            clicks, attempts = with_retries(lambda: _fetch_clicks(c, start, today, sleep),
                                            attempts=3, base_delay=10, label="[tracker]",
                                            sleep=sleep)
        with session_factory() as session:
            since = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
            known = set(session.scalars(select(Click.click_id)
                                        .where(Click.clicked_at >= since - timedelta(days=1))))
            new = [Click(click_id=k["click_id"], brand=k["brand"],
                         clicked_at=datetime.fromisoformat(k["clicked_at"]),
                         traffic_source=k["traffic_source"], gclid=k.get("gclid"),
                         msclkid=k.get("msclkid"), campaign=k.get("campaign"),
                         landing_page=k.get("landing_page"), device=k.get("device"))
                   for k in clicks if k["click_id"] not in known]
            session.add_all(new)
            run = session.get(Run, run_id)
            run.status = "succeeded" if new else "unchanged"
            run.rows_received, run.attempts = len(clicks), attempts
            run.finished_at = _now()
            session.commit()
        log.info("[tracker] %d clicks from %s, %d new.", len(clicks), start, len(new))
    except Exception as exc:
        if isinstance(exc, RetriesExhausted):
            kind, attempts, message = "temporary", exc.attempts, str(exc)
        elif isinstance(exc, PermanentError):
            kind, message = "permanent", f"{type(exc).__name__}: {exc}"
        else:
            kind, message = "unexpected", f"{type(exc).__name__}: {exc}"
            log.exception("[tracker] Click collection failed")
        log.error("[tracker] Run failed (%s): %s", kind, message)
        with session_factory() as session:
            run = session.get(Run, run_id)
            run.status, run.error_kind, run.error = "failed", kind, message[:2000]
            run.attempts, run.finished_at = attempts, _now()
            session.commit()
        _warn_if_failing(session_factory, SOURCE)
    return run_id


# ---------- postbacks ----------

def plan_postbacks(session_factory, rules: dict, now: datetime | None = None) -> dict:
    """Create the postbacks that should exist but don't yet:
    - a paid lead or sale -> tell the tracker (or 'skipped' with no click ID)
    - a reversal of something we already reported -> tell the tracker that too
    Never creates the same postback twice."""
    now = now or _now()
    enabled = {(r.source, r.brand): r.postbacks for r in rules.values()}
    counts = {"planned": 0, "skipped": 0}
    with session_factory() as session:
        existing = {(cid, ev): (status, payout) for cid, ev, status, payout in session.execute(
            select(Postback.conversion_id, Postback.event, Postback.status,
                   Postback.payout_usd))}
        convs = session.execute(
            select(Conversion.id, Conversion.source, Conversion.brand, Conversion.type,
                   Conversion.click_id, Conversion.revenue_usd)
            .where(Conversion.type.in_(["lead", "sale", "reversed"]),
                   Conversion.event_time >= now - POSTBACK_MAX_AGE)).all()
        for c in convs:
            if not enabled.get((c.source, c.brand), True):
                continue
            if c.type in ("lead", "sale"):
                if (c.id, c.type) in existing:
                    continue
                if not c.click_id:
                    session.add(Postback(conversion_id=c.id, event=c.type,
                                         payout_usd=c.revenue_usd, status="skipped",
                                         note="No click ID, so there's nothing to send."))
                    counts["skipped"] += 1
                else:
                    session.add(Postback(conversion_id=c.id, event=c.type,
                                         payout_usd=c.revenue_usd, status="pending"))
                    counts["planned"] += 1
            else:  # reversed: undo what we told the tracker, if we told it anything
                told = next((existing[(c.id, ev)] for ev in ("lead", "sale")
                             if existing.get((c.id, ev), (None,))[0] == "sent"), None)
                if told and (c.id, "reversal") not in existing:
                    session.add(Postback(conversion_id=c.id, event="reversal",
                                         payout_usd=-(told[1] or 0), status="pending"))
                    counts["planned"] += 1
        session.commit()
    if counts["planned"] or counts["skipped"]:
        log.info("[postbacks] Planned %d, skipped %d (no click ID).",
                 counts["planned"], counts["skipped"])
    return counts


def send_postbacks(session_factory, client=None, now: datetime | None = None,
                   limit: int = BATCH) -> dict:
    """Send due postbacks. Temporary failures are retried later with growing
    waits; a click the tracker doesn't know is a permanent failure."""
    now = now or _now()
    counts = {"sent": 0, "retrying": 0, "failed": 0}
    with session_factory() as session:
        due = session.execute(
            select(Postback, Conversion.click_id, Conversion.source, Conversion.conversion_key,
                   Conversion.type)
            .join(Conversion, Conversion.id == Postback.conversion_id)
            .where(Postback.status == "pending",
                   or_(Postback.next_attempt_at.is_(None), Postback.next_attempt_at <= now))
            .order_by(Postback.id).limit(limit)).all()
        if not due:
            return counts
        outages = 0
        with _client(client) as c:
            for pb, click_id, source, key, current_type in due:
                if pb.event in ("lead", "sale") and current_type not in ("lead", "sale"):
                    # Reversed before we got to send it: nothing to tell the tracker.
                    pb.status, pb.note = "skipped", "Reversed before it was sent."
                    continue
                pb.attempts += 1
                params = {"click_id": click_id, "event": pb.event,
                          "payout": f"{pb.payout_usd or 0:.2f}", "currency": "USD",
                          "txid": f"{source}:{key}:{pb.event}"}
                try:
                    r = c.get("/postback", params=params)
                    code = r.status_code
                except httpx.TransportError:
                    code = None
                if code == 200:
                    pb.status, pb.sent_at = "sent", now
                    pb.response = r.json().get("status", "ok")
                    counts["sent"] += 1
                    outages = 0
                elif code == 404:
                    pb.status, pb.response = "failed", "unknown_click"
                    pb.note = "The tracker doesn't know this click ID."
                    counts["failed"] += 1
                elif code is not None and 400 <= code < 500:
                    pb.status, pb.response = "failed", f"http_{code}"
                    pb.note = f"The tracker rejected it ({code})."
                    counts["failed"] += 1
                else:
                    outages += 1
                    if pb.attempts >= MAX_ATTEMPTS:
                        pb.status, pb.response = "failed", "unavailable"
                        pb.note = f"The tracker was unavailable for {pb.attempts} tries."
                        counts["failed"] += 1
                    else:
                        wait = RETRY_MINUTES[pb.attempts - 1]
                        pb.next_attempt_at = now + timedelta(minutes=wait)
                        pb.note = f"Tracker unavailable; trying again in {wait} min."
                        counts["retrying"] += 1
                    if outages >= 5:  # it's down: stop for now instead of hammering it
                        break
        session.commit()
    log.info("[postbacks] Sent %d, retrying %d, failed %d.",
             counts["sent"], counts["retrying"], counts["failed"])
    return counts


def postback_cycle(session_factory, rules: dict, client=None):
    plan_postbacks(session_factory, rules)
    return send_postbacks(session_factory, client=client)
