"""Manual runs and recalculations, requested from the dashboard.

The dashboard can't (and shouldn't) run collectors itself: it has no
browser, and it's read-only apart from one table. It writes a row to
`run_requests`; the worker notices it within a few seconds and does the
work through the same per-source locks as scheduled runs, so a manual run
never overlaps with a scheduled one. Each request records its outcome,
so the table doubles as an audit trail.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select, update

from pipeline.db import Run, RunRequest
from pipeline.scheduler import clicks_once, digest_once, reprocess_once, run_once
from pipeline.sources import SOURCES

log = logging.getLogger("manual")

POLL_SECONDS = 5
BY_NAME = {s.name: s for s in SOURCES}
OPEN = ("pending", "queued", "started")


def _now():
    return datetime.now(timezone.utc)


def recover(session_factory):
    """After a restart, requests that were in flight are tried again.
    Safe, because every run and recalculation is idempotent."""
    with session_factory() as session:
        result = session.execute(
            update(RunRequest).where(RunRequest.status.in_(["queued", "started"]))
            .values(status="pending", note="Retried after the worker restarted"))
        session.commit()
    if result.rowcount:
        log.info("Picked up %d unfinished request(s) from before the restart.",
                 result.rowcount)


def poll(scheduler, session_factory):
    """Hand every pending request to the scheduler. Duplicates of a request
    already waiting are merged into it rather than run twice."""
    with session_factory() as session:
        pending = session.scalars(select(RunRequest).where(RunRequest.status == "pending")
                                  .order_by(RunRequest.id)).all()
        if not pending:
            return
        busy = {(r.source, r.action) for r in session.scalars(
            select(RunRequest).where(RunRequest.status.in_(["queued", "started"])))}
        to_start = []
        for req in pending:
            key = (req.source, req.action)
            if key in busy:
                req.status, req.note = "merged", "Already requested; that request covers this one."
                req.finished_at = _now()
                continue
            busy.add(key)
            req.status = "queued"
            to_start.append(req.id)
        session.commit()
    for request_id in to_start:
        scheduler.add_job(execute, args=[session_factory, request_id],
                          id=f"request-{request_id}", name=f"request-{request_id}")


def execute(session_factory, request_id: int):
    with session_factory() as session:
        req = session.get(RunRequest, request_id)
        req.status, req.started_at = "started", _now()
        source, action, days = req.source, req.action, req.days
        session.commit()
    log.info("Manual request #%d: %s %s", request_id, action, source)

    status, note, run_id = "done", None, None
    try:
        if action == "run":
            if source == "tracker":
                run_id = clicks_once(session_factory, wait=True, days=days)
            else:
                for s in (SOURCES if source == "all" else [BY_NAME[source]]):
                    run_id = run_once(session_factory, s, wait=True, days=days)
            if run_id is None:
                status, note = "failed", "It stayed busy for too long; try again."
            else:
                with session_factory() as session:
                    run = session.get(Run, run_id)
                    if run.status == "failed":
                        status, note = "failed", run.error
        elif action == "digest":
            record = digest_once(session_factory)
            if record.status != "sent":
                status, note = "failed", record.error
            else:
                note = f"Sent to {record.recipients}."
        elif action == "reprocess":
            targets = SOURCES if source == "all" else [BY_NAME[source]]
            changed = sum(reprocess_once(session_factory, s)["changed"] for s in targets)
            note = f"{changed} conversion(s) changed."
        else:
            status, note = "failed", f"Unknown action {action!r}"
    except Exception as exc:
        log.exception("Manual request #%d failed", request_id)
        status, note = "failed", f"{type(exc).__name__}: {exc}"

    with session_factory() as session:
        req = session.get(RunRequest, request_id)
        req.status, req.note, req.run_id = status, (note or "")[:2000] or None, run_id
        req.finished_at = _now()
        session.commit()


RULES_STATE = "rules_fingerprint"


def watch_rules(session_factory, rules_dir: str):
    """When a rules file is added or edited, recalculate everything already
    collected, so a new or corrected rule applies to old conversions too.
    Queued as an ordinary request, so it shows up on Run & recalculate."""
    from pipeline.db import AppState, RawReport
    from pipeline.engine.rules import load_fx, load_rules, rules_fingerprint
    try:
        load_rules(rules_dir)
        load_fx(rules_dir)
    except Exception:
        return  # broken rules: runs already report it; recalculate once fixed
    fingerprint = rules_fingerprint(rules_dir)
    with session_factory() as session:
        state = session.get(AppState, RULES_STATE)
        if state is not None and state.value == fingerprint:
            return
        has_data = session.scalar(select(RawReport.id).limit(1)) is not None
        if state is None:
            session.add(AppState(key=RULES_STATE, value=fingerprint))
        else:
            state.value = fingerprint
        if has_data:
            already = session.scalar(select(RunRequest.id).where(
                RunRequest.source == "all", RunRequest.action == "reprocess",
                RunRequest.status.in_(OPEN)).limit(1))
            if not already:
                session.add(RunRequest(source="all", action="reprocess", status="pending",
                                       requested_by="rules change"))
                log.info("Rules files changed: recalculating everything collected.")
        session.commit()
