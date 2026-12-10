"""Runs every source on its own timetable.

Each source gets its own interval, and sources run side by side, so a slow
portal never holds up a fast API. A source never overlaps with itself, even
when someone asks for a manual run: scheduled and manual runs share one lock
per source. Rules are reloaded from disk for every run, so a rule change
takes effect on the next run without restarting anything.
"""

import functools
import logging
import os
import signal
import sys
import threading
from datetime import datetime, timedelta, timezone

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from pipeline.engine.rules import load_fx, load_rules
from pipeline.db import RawReport
from pipeline.ingest import record_failed_run, reprocess_source, run_source
from pipeline.settings import daily_time, interval_for
from pipeline.statements import statements_once
from pipeline.sources import BACKFILL_DAYS, SOURCES, Source

log = logging.getLogger("scheduler")

RULES_DIR = os.environ.get("RULES_DIR", "rules")

def first_collection(session_factory, source: str) -> bool:
    """True until something has been collected from this source."""
    from sqlalchemy import select
    with session_factory() as session:
        return session.scalar(select(RawReport.id).where(RawReport.source == source)
                              .limit(1)) is None


def load_current_rules():
    return load_rules(RULES_DIR), load_fx(RULES_DIR)


# One lock per source, shared by scheduled runs, manual runs and
# recalculations, so two of them can never work on a source at once.
LOCKS = {s.name: threading.Lock() for s in SOURCES}
MANUAL_WAIT_SECONDS = 600


def run_once(session_factory, source: Source, wait: bool = False, days: int | None = None):
    """Run one source and return the run's id.

    Scheduled runs don't wait: if the source is busy, this one is skipped
    (returns None). Manual runs wait for the current one to finish. A broken
    rules file fails the run, with the reason recorded, instead of crashing
    the worker."""
    lock = LOCKS.setdefault(source.name, threading.Lock())
    if not lock.acquire(timeout=MANUAL_WAIT_SECONDS if wait else 0):
        log.info("[%s] Already running; skipping this one.", source.name)
        return None
    try:
        try:
            rules, fx = load_current_rules()
        except Exception as exc:
            return record_failed_run(session_factory, source.name, "permanent",
                                     f"Rules files are invalid: {exc}")
        fetch = source.fetch
        if days:
            log.info("[%s] Collecting the last %d days, as requested.", source.name, days)
            fetch = functools.partial(source.fetch, days=days)
        elif first_collection(session_factory, source.name):
            log.info("[%s] First collection: backfilling %d days.", source.name, BACKFILL_DAYS)
            fetch = functools.partial(source.fetch, days=BACKFILL_DAYS)
        return run_source(session_factory, source.name, fetch, source.parse,
                          source.content_type, rules, fx,
                          replaces_report_dates=source.replaces_report_dates)
    finally:
        lock.release()


def reprocess_once(session_factory, source: Source) -> dict:
    """Re-apply the current rules to a source's stored data (no network)."""
    rules, fx = load_current_rules()
    lock = LOCKS.setdefault(source.name, threading.Lock())
    if not lock.acquire(timeout=MANUAL_WAIT_SECONDS):
        raise TimeoutError(f"{source.name} stayed busy for {MANUAL_WAIT_SECONDS}s")
    try:
        return reprocess_source(session_factory, source.name, source.parse, rules, fx,
                                replaces_report_dates=source.replaces_report_dates)
    finally:
        lock.release()


POSTBACK_SECONDS = 60


def clicks_once(session_factory, wait: bool = False, days: int | None = None):
    """Collect clicks from the tracker (same locking as the networks)."""
    from pipeline import tracker
    lock = LOCKS.setdefault(tracker.SOURCE, threading.Lock())
    if not lock.acquire(timeout=MANUAL_WAIT_SECONDS if wait else 0):
        return None
    try:
        return tracker.collect_clicks(session_factory, days=days)
    finally:
        lock.release()


def postbacks_once(session_factory):
    from pipeline import tracker
    try:
        rules = load_rules(RULES_DIR)
    except Exception:
        log.warning("Rules files are invalid; postbacks wait until they're fixed.")
        return
    tracker.postback_cycle(session_factory, rules)


def alerts_once(session_factory):
    from pipeline import alerts
    try:
        rules = load_rules(RULES_DIR)
    except Exception:
        log.warning("Rules files are invalid; alerts wait until they're fixed.")
        return
    alerts.check(session_factory, rules)


def digest_once(session_factory):
    """Refresh alerts, then send the digest. Returns the Digest record."""
    from pipeline import digest
    alerts_once(session_factory)
    return digest.send(session_factory, load_rules(RULES_DIR))


def start(session_factory):
    scheduler = BlockingScheduler(
        # Room for every source plus manual requests running alongside.
        executors={"default": ThreadPoolExecutor(max_workers=len(SOURCES) * 2 + 1)},
        job_defaults={
            "max_instances": 1,        # never overlap a source with itself
            "coalesce": True,          # missed several runs? do one, not all
            "misfire_grace_time": 300,
        },
        timezone="UTC",
    )
    for source in SOURCES:
        if daily := daily_time(source.name):
            # Read once a day at a set local time (the email inbox), and
            # once at start-up so a restart never leaves a day unread.
            (hour, minute), tz = (int(x) for x in daily[0].split(":")), daily[1]
            scheduler.add_job(
                run_once, CronTrigger(hour=hour, minute=minute, timezone=tz),
                args=[session_factory, source], id=source.name, name=source.name,
                next_run_time=datetime.now(timezone.utc))
            log.info("Scheduled %s daily at %s (%s)", source.name, daily[0], tz)
            continue
        minutes = interval_for(source.name)
        scheduler.add_job(
            run_once, "interval", args=[session_factory, source],
            minutes=minutes, jitter=30,           # spread runs out a little
            id=source.name, name=source.name,
            next_run_time=datetime.now(timezone.utc),  # first run right away
        )
        log.info("Scheduled %s every %d minutes", source.name, minutes)

    # The tracker: collect clicks on a schedule, send postbacks every minute.
    from pipeline import tracker
    if tracker.configured():
        minutes = interval_for(tracker.SOURCE)
        scheduler.add_job(clicks_once, "interval", args=[session_factory], minutes=minutes,
                          jitter=30, id=tracker.SOURCE, name=tracker.SOURCE,
                          next_run_time=datetime.now(timezone.utc))
        scheduler.add_job(postbacks_once, "interval", args=[session_factory],
                          seconds=POSTBACK_SECONDS, id="postbacks", name="postbacks")
        log.info("Scheduled tracker clicks every %d minutes, postbacks every %d s",
                 minutes, POSTBACK_SECONDS)

    # Alerts every hour (first check once the first collections are in),
    # and the morning digest at a fixed local time.
    # Networks' monthly statements arrive in the reports inbox on the 1st;
    # read them with the daily inbox read (and at start-up).
    at, tz = daily_time("email")
    scheduler.add_job(statements_once, CronTrigger(hour=int(at[:2]), minute=int(at[3:]),
                                                   timezone=tz),
                      args=[session_factory], id="statements", name="statements",
                      next_run_time=datetime.now(timezone.utc) + timedelta(seconds=90))
    scheduler.add_job(alerts_once, "interval", args=[session_factory], minutes=60,
                      id="alerts", name="alerts",
                      next_run_time=datetime.now(timezone.utc) + timedelta(minutes=3))
    from pipeline import digest
    cfg = digest.settings()
    if cfg["host"]:
        hour, minute = (int(x) for x in cfg["time"].split(":"))
        scheduler.add_job(digest_once, CronTrigger(hour=hour, minute=minute,
                                                   timezone=cfg["timezone"]),
                          args=[session_factory], id="digest", name="digest")
        log.info("Morning digest at %s (%s) to %s", cfg["time"], cfg["timezone"], cfg["to"])

    # Manual requests from the dashboard (see pipeline/manual.py).
    from pipeline import manual
    manual.recover(session_factory)
    scheduler.add_job(manual.poll, "interval", args=[scheduler, session_factory],
                      seconds=manual.POLL_SECONDS, id="requests", name="requests")
    # A changed rules file is applied to everything already collected.
    scheduler.add_job(manual.watch_rules, "interval", args=[session_factory, RULES_DIR],
                      seconds=60, id="rules", name="rules",
                      next_run_time=datetime.now(timezone.utc) + timedelta(seconds=20))

    # Docker stops containers with SIGTERM: finish cleanly instead of
    # being killed mid-write after the 10 second grace period.
    def stop(*_):
        log.info("Stopping: no new runs will start.")
        scheduler.shutdown(wait=False)
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)

    scheduler.start()
