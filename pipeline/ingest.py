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
from pipeline.errors import SourceError
from pipeline.models import SourceRow
from pipeline.retry import RetriesExhausted, with_retries

log = logging.getLogger(__name__)

TRACKED_FIELDS = ("type", "rule_applied", "revenue_usd", "local_date")
ALERT_AFTER_FAILURES = 3


def _drop_repeats(rows: list[SourceRow]) -> list[SourceRow]:
    """The same conversion can appear twice in one pull (e.g. a portal's
    pages shift while it's being read). Keep the last copy of each."""
    latest = {(r.brand, r.conversion_id): r for r in rows}
    return list(latest.values())


def _warn_if_failing(session_factory, source: str):
    with session_factory() as session:
        recent = session.scalars(
            select(Run.status).where(Run.source == source,
                                     Run.status != "running")
            .order_by(Run.id.desc()).limit(ALERT_AFTER_FAILURES)
        ).all()
    if len(recent) == ALERT_AFTER_FAILURES and all(s == "failed" for s in recent):
        log.warning("[%s] ALERT: the last %d runs all failed. Needs a look.",
                    source, ALERT_AFTER_FAILURES)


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
        # Times are stored in UTC. Some databases (SQLite, used in tests)
        # hand them back without the timezone, so put it back.
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seen.setdefault((brand, key), (when, conv_key))
    return seen


def _save(session, decisions: list[Decision], raw_report_id, changes: list | None = None):
    """Insert new conversions; update changed ones and keep their history.
    Running the same data twice changes nothing.

    raw_report_id is one id for all decisions, or a function giving the id
    of the raw report each row came from (used when reprocessing)."""
    raw_id_for = raw_report_id if callable(raw_report_id) else (lambda _row: raw_report_id)
    counts = {"new": 0, "changed": 0, "unchanged": 0}
    for d in decisions:
        r = d.row
        raw_report_id = raw_id_for(r)
        existing = session.scalar(select(Conversion).where(
            Conversion.source == r.source,
            Conversion.brand == r.brand,
            Conversion.conversion_key == r.conversion_id,
        ))
        values = {
            "click_id": r.click_id,
            "type": d.type,
            "rule_applied": d.rule_applied,
            # Always store UTC; each brand's own date is in local_date.
            "event_time": r.event_time.astimezone(timezone.utc),
            "local_date": d.local_date,
            "revenue_usd": d.revenue_usd,
            "original_amount": d.original_amount,
            "original_currency": d.original_currency,
            "dedupe_key": d.dedupe_key,
        }
        if changes is not None and (existing is None or any(
                getattr(existing, f) != values[f] for f in ("type", "revenue_usd"))):
            changes.append({"brand": r.brand, "conversion": r.conversion_id,
                            "before_type": existing.type if existing else None,
                            "before_usd": float(existing.revenue_usd or 0) if existing else 0.0,
                            "after_type": d.type, "after_usd": float(d.revenue_usd or 0),
                            "rule": d.rule_applied})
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


def _process(session, rows, raw_report_id, rules, fx, replaces_report_dates,
             first_seen=None, changes=None):
    """Rules, then save. Shared by live runs and reprocessing."""
    brands = sorted({r.brand for r in rows})
    if first_seen is None:
        first_seen = _first_seen(session, brands)
    decisions, unknown = apply_rules(rows, rules, fx, first_seen)
    counts = _save(session, decisions, raw_report_id, changes)
    if replaces_report_dates and not callable(raw_report_id):
        counts["removed"] = _retire_missing(session, rows, raw_report_id)
    return decisions, unknown, counts


def _log_outcome(source, rows, decisions, unknown, counts):
    by_type = {}
    for d in decisions:
        by_type[d.type] = by_type.get(d.type, 0) + 1
    log.info("[%s] %d rows: %s. Saved %s.", source, len(rows), by_type, counts)
    if unknown:
        names = sorted({r.brand for r in unknown})
        log.info("[%s] %d rows skipped, no rules file yet for: %s",
                 source, len(unknown), ", ".join(names))


def record_failed_run(session_factory, source: str, kind: str, message: str):
    """Record a run that failed before collecting anything (e.g. a broken
    rules file), so the failure is visible next to the source's other runs."""
    now = datetime.now(timezone.utc)
    with session_factory() as session:
        run = Run(source=source, status="failed", error_kind=kind,
                  error=message[:2000], attempts=0, finished_at=now)
        session.add(run)
        session.commit()
        run_id = run.id
    log.error("[%s] Run failed (%s): %s", source, kind, message)
    _warn_if_failing(session_factory, source)
    return run_id


def run_source(
    session_factory,
    source: str,
    fetch: Callable[[], bytes],
    parse: Callable[[bytes], list[SourceRow]],
    content_type: str,
    rules: dict,
    fx,
    replaces_report_dates: bool = False,
    retry_attempts: int = 3,
    retry_base_delay: float = 15,
    sleep=None,
):
    """Run one source end to end, record the outcome in `runs`, and return
    the run's id.

    Fetching is retried after temporary errors. Permanent errors and bugs
    fail the run straight away, with the reason recorded.
    """
    with session_factory() as session:
        run = Run(source=source, status="running")
        session.add(run)
        session.commit()
        run_id = run.id

    attempts = None
    try:
        retry_kwargs = {"sleep": sleep} if sleep else {}
        content, attempts = with_retries(fetch, attempts=retry_attempts,
                                         base_delay=retry_base_delay,
                                         label=f"[{source}]", **retry_kwargs)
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
                run.attempts = attempts
                run.finished_at = datetime.now(timezone.utc)
                session.commit()
                log.info("[%s] Export identical to the last one, skipped.", source)
                return run_id

            raw = RawReport(run_id=run_id, source=source,
                            content_hash=content_hash, content_type=content_type,
                            content=gzip.compress(content))
            session.add(raw)
            session.flush()  # gives raw.id without committing yet

            rows = _drop_repeats(parse(content))
            decisions, unknown, counts = _process(session, rows, raw.id, rules, fx,
                                                  replaces_report_dates)
            if unknown:
                names = sorted({r.brand for r in unknown})
                run.note = (f"No rules file for {', '.join(names)}, so "
                            f"{len(unknown)} of its conversions weren't counted.")

            run.status = "succeeded"
            run.rows_received = len(rows)
            run.attempts = attempts
            run.finished_at = datetime.now(timezone.utc)
            session.commit()

        _log_outcome(source, rows, decisions, unknown, counts)

    except Exception as exc:
        if isinstance(exc, RetriesExhausted):
            kind, attempts, message = "temporary", exc.attempts, str(exc)
        elif isinstance(exc, SourceError):
            kind = "permanent"
            attempts = getattr(exc, "attempts", attempts)
            message = f"{type(exc).__name__}: {exc}"
        else:
            kind, message = "unexpected", f"{type(exc).__name__}: {exc}"
        if kind == "unexpected":
            log.exception("[%s] Run failed with an unexpected error", source)
        else:
            log.error("[%s] Run failed (%s): %s", source, kind, message)
        with session_factory() as session:
            run = session.get(Run, run_id)
            run.status = "failed"
            run.error_kind = kind
            run.attempts = attempts
            run.error = message[:2000]
            run.finished_at = datetime.now(timezone.utc)
            session.commit()
        _warn_if_failing(session_factory, source)
    return run_id


def reprocess_source(session_factory, source: str, parse, rules, fx,
                     replaces_report_dates: bool = False, preview: list | None = None):
    """Re-apply the current rules to every raw report already stored for a
    source, without contacting the network. This is what keeping the raw
    copies is for: fix a rule, reprocess, and history shows what changed.

    With `preview` (a list), nothing is saved: every conversion whose type
    or revenue would change is appended to it, and the work is rolled back.

    Each conversion is taken from the newest raw report that contains it,
    and every conversion is decided once, so nothing flips back and forth.
    For sources that send a whole report per day, a day is taken entirely
    from the newest report covering it.
    """
    started = datetime.now(timezone.utc)
    latest: dict[tuple[str, str], SourceRow] = {}
    origin: dict[tuple[str, str], int] = {}
    days_done: set[tuple[str, str]] = set()

    with session_factory() as session:
        raw_ids = session.scalars(
            select(RawReport.id).where(RawReport.source == source)
            .order_by(RawReport.id.desc())
        ).all()
        for raw_id in raw_ids:
            content = gzip.decompress(session.get(RawReport, raw_id).content)
            days_here = set()
            for row in parse(content):
                key = (row.brand, row.conversion_id)
                if replaces_report_dates:
                    day = (row.brand, row.extra["report_date"])
                    if day in days_done:
                        continue
                    days_here.add(day)
                if key not in latest:
                    latest[key] = row
                    origin[key] = raw_id
            days_done |= days_here
            session.expunge_all()  # don't keep every raw file in memory

        rows = list(latest.values())
        decisions, unknown, counts = _process(
            session, rows, lambda r: origin[(r.brand, r.conversion_id)],
            rules, fx, replaces_report_dates, first_seen={}, changes=preview)
        if preview is not None:
            session.rollback()
            return counts
        session.add(Run(source=source, status="reprocessed", rows_received=len(rows),
                        attempts=0, started_at=started,
                        finished_at=datetime.now(timezone.utc)))
        session.commit()

    log.info("[%s] Reprocessed %d raw report(s).", source, len(raw_ids))
    _log_outcome(source, rows, decisions, unknown, counts)
    return counts
