"""Turning the numbers into alerts an account manager can act on.

Checks run every hour and before each morning digest. Each alert is stored
once (kind, subject and day are unique), so re-checking never duplicates.
On a fresh system the last two weeks are checked too, so history shows up.
"""

import logging
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from pipeline import insights
from pipeline.db import Alert, Run
from pipeline.settings import stale_after

log = logging.getLogger("alerts")

NETWORKS = ["partnerhive", "referra", "clickwell", "email", "tracker"]
NETWORK_NAMES = {"partnerhive": "Partnerhive", "referra": "Referra", "clickwell": "Clickwell",
                 "email": "Email reports", "tracker": "Trackline clicks"}
LOOKBACK_DAYS = 14
OK = ("succeeded", "unchanged", "reprocessed")


def company_today() -> date:
    """'Today' where the account managers are (DIGEST_TIMEZONE)."""
    return datetime.now(ZoneInfo(os.environ.get("DIGEST_TIMEZONE", "Europe/London"))).date()


def network_problems(session, now: datetime | None = None) -> list[dict]:
    """Networks that have stopped updating or keep failing."""
    now = now or datetime.now(timezone.utc)
    problems = []
    for source in NETWORKS:
        statuses = session.scalars(select(Run.status).where(Run.source == source,
                                                            Run.status != "running")
                                   .order_by(Run.id.desc()).limit(3)).all()
        if not statuses:
            continue
        last_ok = session.scalar(select(func.max(Run.finished_at))
                                 .where(Run.source == source, Run.status.in_(OK)))
        if last_ok is not None and last_ok.tzinfo is None:
            last_ok = last_ok.replace(tzinfo=timezone.utc)
        limit = stale_after(source)
        failing = len(statuses) == 3 and all(s == "failed" for s in statuses)
        stale = last_ok is None or now - last_ok > limit
        if failing or stale:
            hours = None if last_ok is None else int((now - last_ok).total_seconds() // 3600)
            since = ("hasn't delivered any data yet" if hours is None
                     else f"hasn't updated for {hours} hour(s)" if hours else
                     "keeps failing")
            problems.append({"kind": "network", "subject": source, "severity": "critical",
                             "message": f"{NETWORK_NAMES[source]} {since}. Its brands' "
                                        f"numbers may be incomplete until it's fixed."})
    return problems


def check(session_factory, rules: dict, today: date | None = None,
          lookback: int = LOOKBACK_DAYS) -> int:
    """Store new alerts; return how many were added."""
    today = today or company_today()
    engine = session_factory.kw["bind"]
    with engine.connect() as conn:
        conversions = insights.load_conversions(
            conn, today - timedelta(days=lookback + insights.HISTORY_DAYS + 1), today)
    days = insights.daily(conversions, today - timedelta(days=lookback + insights.HISTORY_DAYS),
                          today)

    with session_factory() as session:
        problems = network_problems(session)
        behind = {p["subject"] for p in problems}
        incomplete = {r.brand for r in rules.values() if r.source in behind}
        found = []
        for n in range(lookback, 0, -1):
            day = today - timedelta(days=n)
            # Yesterday's numbers for a network that's behind aren't final.
            skip = incomplete if n == 1 else ()
            found += insights.unusual_days(days, day, skip_brands=skip)
        found += [{**p, "day": today} for p in problems]

        existing = set(session.execute(select(Alert.kind, Alert.subject, Alert.day)
                                       .where(Alert.day >= today - timedelta(days=lookback))).all())
        added = 0
        for a in found:
            if (a["kind"], a["subject"], a["day"]) in existing:
                continue
            session.add(Alert(kind=a["kind"], subject=a["subject"], day=a["day"],
                              severity=a["severity"], message=a["message"]))
            existing.add((a["kind"], a["subject"], a["day"]))
            added += 1
        session.commit()
    if added:
        log.info("[alerts] %d new alert(s).", added)
    return added
