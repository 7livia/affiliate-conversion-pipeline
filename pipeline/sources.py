"""Every source the worker collects from, in one place.

A source is: how to fetch raw content, how to parse it, and what kind of
content it is. Adding a network means adding an entry here.
"""

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from pipeline.adapters import clickwell as clickwell_adapter
from pipeline.adapters import kestrel_email as kestrel_adapter
from pipeline.adapters import partnerhive as partnerhive_adapter
from pipeline.adapters import referra as referra_adapter
from pipeline.collectors import clickwell as clickwell_collector
from pipeline.collectors import email_imap
from pipeline.collectors import partnerhive as partnerhive_collector
from pipeline.collectors import referra as referra_collector

from pipeline.settings import BACKFILL_DAYS, MAX_MANUAL_DAYS, WINDOW_DAYS  # noqa: F401


@dataclass(frozen=True)
class Source:
    name: str
    fetch: Callable[..., bytes]   # fetch(days=...) -> raw content
    parse: Callable[[bytes], list]
    content_type: str
    # True for sources that send a complete report per day, where a newer
    # report replaces the older one instead of adding to it.
    replaces_report_dates: bool = False


def _window(tz, days):
    """The last `days` days, as dates in the network's own timezone."""
    end = datetime.now(tz).date()
    return end - timedelta(days=days - 1), end


def fetch_partnerhive(days=WINDOW_DAYS):
    start, end = _window(timezone.utc, days)  # Partnerhive dates are UTC
    return partnerhive_collector.collect(
        base_url=os.environ["PARTNERHIVE_URL"],
        username=os.environ["PARTNERHIVE_USERNAME"],
        password=os.environ["PARTNERHIVE_PASSWORD"],
        start=start, end=end,
    )


def fetch_clickwell(days=WINDOW_DAYS):
    start, end = _window(ZoneInfo("America/New_York"), days)  # account timezone
    return clickwell_collector.collect(
        base_url=os.environ["CLICKWELL_URL"],
        api_key=os.environ["CLICKWELL_API_KEY"],
        start=start, end=end,
    )


def fetch_referra(days=WINDOW_DAYS):
    # Referra's date range depends on the account timezone, which the
    # collector reads from the page itself.
    return referra_collector.collect(
        base_url=os.environ["REFERRA_URL"],
        email=os.environ["REFERRA_EMAIL"],
        password=os.environ["REFERRA_PASSWORD"],
        window_days=days,
    )


def fetch_kestrel_email(days=WINDOW_DAYS):
    # The mailbox decides what's there; the collector reads the last two weeks.
    return email_imap.collect(
        host=os.environ["IMAP_HOST"],
        port=int(os.environ.get("IMAP_PORT", "143")),
        username=os.environ["IMAP_USERNAME"],
        password=os.environ["IMAP_PASSWORD"],
        sender=kestrel_adapter.SENDER,
        use_ssl=os.environ.get("IMAP_SSL", "false").lower() == "true",
        lookback_days=max(email_imap.LOOKBACK_DAYS, days),
    )


SOURCES = [
    Source("partnerhive", fetch_partnerhive, partnerhive_adapter.parse, "text/csv"),
    Source("referra", fetch_referra, referra_adapter.parse, "application/json"),
    Source("clickwell", fetch_clickwell, clickwell_adapter.parse, "application/json"),
    Source("email", fetch_kestrel_email, kestrel_adapter.parse, "application/json",
           replaces_report_dates=True),
]
