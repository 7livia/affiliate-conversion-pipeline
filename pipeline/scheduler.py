"""Runs every source on its own timetable.

Each source gets its own interval, and sources run side by side, so a slow
portal never holds up a fast API. A source never overlaps with itself: if
a run is still going when the next one is due, the next one is skipped.
Rules are reloaded from disk for every run, so a rule change takes effect
on the next run without restarting anything.
"""

import logging
import os
import signal
import sys
from datetime import datetime, timezone

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler

from pipeline.engine.rules import load_fx, load_rules
from pipeline.ingest import record_failed_run, run_source
from pipeline.sources import SOURCES, Source

log = logging.getLogger("scheduler")

RULES_DIR = os.environ.get("RULES_DIR", "rules")

# Minutes between runs; each can be overridden, e.g. INTERVAL_CLICKWELL=5.
DEFAULT_INTERVALS = {"partnerhive": 15, "referra": 20, "clickwell": 10, "email": 30}


def interval_for(source: str) -> int:
    return int(os.environ.get(f"INTERVAL_{source.upper()}",
                              DEFAULT_INTERVALS.get(source, 30)))


def load_current_rules():
    return load_rules(RULES_DIR), load_fx(RULES_DIR)


def run_once(session_factory, source: Source):
    """One scheduled run. A broken rules file fails this run, with the
    reason recorded, instead of crashing the worker."""
    try:
        rules, fx = load_current_rules()
    except Exception as exc:
        record_failed_run(session_factory, source.name, "permanent",
                          f"Rules files are invalid: {exc}")
        return
    run_source(session_factory, source.name, source.fetch, source.parse,
               source.content_type, rules, fx,
               replaces_report_dates=source.replaces_report_dates)


def start(session_factory):
    scheduler = BlockingScheduler(
        executors={"default": ThreadPoolExecutor(max_workers=len(SOURCES))},
        job_defaults={
            "max_instances": 1,        # never overlap a source with itself
            "coalesce": True,          # missed several runs? do one, not all
            "misfire_grace_time": 300,
        },
        timezone="UTC",
    )
    for source in SOURCES:
        minutes = interval_for(source.name)
        scheduler.add_job(
            run_once, "interval", args=[session_factory, source],
            minutes=minutes, jitter=30,           # spread runs out a little
            id=source.name, name=source.name,
            next_run_time=datetime.now(timezone.utc),  # first run right away
        )
        log.info("Scheduled %s every %d minutes", source.name, minutes)

    # Docker stops containers with SIGTERM: finish cleanly instead of
    # being killed mid-write after the 10 second grace period.
    def stop(*_):
        log.info("Stopping: no new runs will start.")
        scheduler.shutdown(wait=False)
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)

    scheduler.start()
