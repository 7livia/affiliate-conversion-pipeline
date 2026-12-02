"""Pulls conversions from the Clickwell API, following every page.

The raw report keeps every page exactly as the API returned it, so the
stored copy is a faithful record of what the network said.
"""

import json
import logging
from datetime import date

import httpx

log = logging.getLogger(__name__)

PER_PAGE = 100       # Clickwell caps this server-side; we follow next_page
MAX_PAGES = 200      # safety stop, in case the API ever loops
TIMEOUT_SECONDS = 30


class CollectorError(Exception):
    pass


def collect(base_url: str, api_key: str, start: date, end: date) -> bytes:
    pages = []
    page = 1
    with httpx.Client(base_url=base_url, timeout=TIMEOUT_SECONDS,
                      headers={"X-Api-Key": api_key}) as client:
        while page is not None:
            if len(pages) >= MAX_PAGES:
                raise CollectorError(f"Stopped after {MAX_PAGES} pages")
            response = client.get("/v1/conversions", params={
                "from": start.isoformat(), "to": end.isoformat(),
                "page": page, "per_page": PER_PAGE,
            })
            if response.status_code == 401:
                raise CollectorError("API key rejected (401)")
            if response.status_code != 200:
                raise CollectorError(
                    f"Clickwell returned {response.status_code}: {response.text[:300]}")
            body = response.json()
            pages.append(body)
            page = body.get("next_page")

    total = pages[0].get("total") if pages else 0
    log.info("Fetched %d page(s), %s conversions", len(pages), total)
    return json.dumps({"from": start.isoformat(), "to": end.isoformat(),
                       "pages": pages}).encode("utf-8")
