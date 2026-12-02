"""One collection run, start to finish:

collect -> store raw (skip if identical) -> adapt -> apply rules -> save.
"""

import gzip
import hashlib
import logging
from datetime import date, datetime, timezone
from typing import Callable

from sqlalchemy import select

from pipeline.db import Conversion, RawReport, Run
from pipeline.engine.engine import Decision, apply_rules
from pipeline.models import SourceRow

log = logging.getLogger(__name__)

TRACKED_FIELDS = ("type", "rule_applied", "revenue_usd", "local_date")


def _first_seen(session, brands):
    """Earliest counted conversion per (brand, dedupe key) already stored."""
    rows = session.execute(
        select(Conversion.brand, Conversion.dedupe_key,
               Conversion.event_time, Conversion.conversion_key)
        .where(Conversion.brand.in_(brands),
               Conversion.dedupe_key.is_not(None),
               Conversion.type.in_(["lead", "sale"]))
        .order_by(Conversion.event_time)
    )
    seen = {}
    for brand, key, when, conv_key in rows:
        seen.setdefault((brand, key), (when, conv_key))
    return seen


def _save(session, decisions: list[Decision], raw_report_id: int):
    """Insert new conversions; update changed ones and keep their history.
    Running the same data twice changes nothing."""
    counts = {"new": 0, "changed": 0, "unchanged": 0}
    for d in decisions:
        r = d.row
        existing = session.scalar(select(Conversion).where(
            Conversion.source == r.source,
            Conversion.brand == r.brand,
            Conversion.conversion_key == r.conversion_id,
        ))
        values = {
            "click_id": r.click_id,
            "type": d.type,
            "rule_applied": d.rule_applied,
            "event_time": r.event_time,
            "local_date": d.local_date,
            "revenue_usd": d.revenue_usd,
            "original_amount": d.original_amount,
            "original_currency": d.original_currency,
            "dedupe_key": d.dedupe_key,
        }
        if existing is None:
            session.add(Conversion(source=r.source, brand=r.brand,
                                   conversion_key=r.conversion_id,
                                   raw_report_id=raw_report_id,
                                   history=[], **values))
            counts["new"] += 1
            continue

        if all(getattr(existing, f) == values[f] for f in TRACKED_FIELDS):
            counts["unchanged"] += 1
            continue

        previous = {f: str(getattr(existing, f)) for f in TRACKED_FIELDS}
        previous["until"] = datetime.now(timezone.utc).isoformat()
        existing.history = [*existing.history, previous]
        for key, value in values.items():
            setattr(existing, key, value)
        existing.raw_report_id = raw_report_id
        counts["changed"] += 1
    return counts


def _retire_missing(session, rows: list[SourceRow], raw_report_id: int) -> int:
    """For sources that send a complete report per day (email), a conversion
    that was in an earlier version of a day's report but not in the latest
    one is no longer counted. History keeps what it used to be."""
    present = {}
    for r in rows:
        key = (r.source, r.brand, date.fromisoformat(r.extra["report_date"]))
        present.setdefault(key, set()).add(r.conversion_id)

    retired = 0
    for (source, brand, report_day), keys in present.items():
        stale = session.scalars(select(Conversion).where(
            Conversion.source == source,
            Conversion.brand == brand,
            Conversion.local_date == report_day,
            Conversion.conversion_key.not_in(keys),
        ))
        for conv in stale:
            if conv.rule_applied.startswith("removed:"):
                continue
            previous = {f: str(getattr(conv, f)) for f in TRACKED_FIELDS}
            previous["until"] = datetime.now(timezone.utc).isoformat()
            conv.history = [*conv.history, previous]
            conv.type = "ignored"
            conv.revenue_usd = None
            conv.rule_applied = f"removed: not in the latest report for {report_day}"
            conv.raw_report_id = raw_report_id
            retired += 1
    return retired


def run_source(
    session_factory,
    source: str,
    fetch: Callable[[], bytes],
    parse: Callable[[bytes], list[SourceRow]],
    content_type: str,
    rules: dict,
    fx,
    replaces_report_dates: bool = False,
):
    """Run one source end to end and record the outcome in `runs`."""
    with session_factory() as session:
        run = Run(source=source, status="running")
        session.add(run)
        session.commit()
        run_id = run.id

    try:
        content = fetch()
        content_hash = hashlib.sha256(content).hexdigest()

        with session_factory() as session:
            run = session.get(Run, run_id)
            last = session.scalar(
                select(RawReport).where(RawReport.source == source)
                .order_by(RawReport.id.desc()).limit(1)
            )
            if last is not None and last.content_hash == content_hash:
                run.status = "unchanged"
                run.rows_received = 0
                run.finished_at = datetime.now(timezone.utc)
                session.commit()
                log.info("[%s] Export identical to the last one, skipped.", source)
                return

            raw = RawReport(run_id=run_id, source=source,
                            content_hash=content_hash, content_type=content_type,
                            content=gzip.compress(content))
            session.add(raw)
            session.flush()  # gives raw.id without committing yet

            rows = parse(content)
            brands = sorted({r.brand for r in rows})
            decisions, unknown = apply_rules(rows, rules, fx,
                                             _first_seen(session, brands))
            counts = _save(session, decisions, raw.id)
            if replaces_report_dates:
                counts["removed"] = _retire_missing(session, rows, raw.id)

            run.status = "succeeded"
            run.rows_received = len(rows)
            run.finished_at = datetime.now(timezone.utc)
            session.commit()

        by_type = {}
        for d in decisions:
            by_type[d.type] = by_type.get(d.type, 0) + 1
        log.info("[%s] %d rows: %s. Saved %s.", source, len(rows), by_type, counts)
        if unknown:
            names = sorted({r.brand for r in unknown})
            log.info("[%s] %d rows skipped, no rules file yet for: %s",
                     source, len(unknown), ", ".join(names))

    except Exception as exc:
        log.exception("[%s] Run failed", source)
        with session_factory() as session:
            run = session.get(Run, run_id)
            run.status = "failed"
            run.error = f"{type(exc).__name__}: {exc}"[:2000]
            run.finished_at = datetime.now(timezone.utc)
            session.commit()
