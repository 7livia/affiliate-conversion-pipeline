"""Settings shared by the worker and the dashboard."""

import os
from datetime import timedelta

# Minutes between runs; each can be overridden, e.g. INTERVAL_CLICKWELL=5.
DEFAULT_INTERVALS = {"partnerhive": 15, "referra": 20, "clickwell": 10, "tracker": 15}

# Sources read once a day at a set local time, not every few minutes.
# Kestrel emails yesterday's report around 06:00 Chicago time, so the
# reports inbox is read an hour later. Override with e.g. EMAIL_CHECK_TIME=08:30.
DAILY_SOURCES = {"email": ("07:00", "America/Chicago")}


def daily_time(source: str) -> tuple[str, str] | None:
    """(HH:MM, timezone) for a source read once a day, else None."""
    if source not in DAILY_SOURCES:
        return None
    at, tz = DAILY_SOURCES[source]
    return (os.environ.get(f"{source.upper()}_CHECK_TIME", at),
            os.environ.get(f"{source.upper()}_CHECK_TIMEZONE", tz))


def interval_for(source: str) -> int:
    """Minutes between runs (a daily source: a day)."""
    if source in DAILY_SOURCES:
        return 24 * 60
    return int(os.environ.get(f"INTERVAL_{source.upper()}",
                              DEFAULT_INTERVALS.get(source, 30)))


def stale_after(source: str) -> timedelta:
    """How long without a good update before a source counts as behind:
    three missed checks, or for a daily source, a missed day plus slack."""
    if source in DAILY_SOURCES:
        return timedelta(hours=26)
    return timedelta(minutes=3 * interval_for(source))


def schedule_text(source: str) -> str:
    """The schedule in words, for people."""
    if daily := daily_time(source):
        at, tz = daily
        return f"Read once a day at {at} {tz.split('/')[-1].replace('_', ' ')} time"
    return f"Checks every {interval_for(source)} min"


# How far back collections go (days).
WINDOW_DAYS = 7          # every scheduled check: enough to catch late reversals
BACKFILL_DAYS = 31       # a network's first collection: a month
MAX_MANUAL_DAYS = 90     # the furthest back a manual run goes (fetched in 31-day parts)
