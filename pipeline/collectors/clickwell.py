"""Pulls conversions from the Clickwell API, following every page.

Each request is retried on its own when the API rate-limits us (429,
honouring the Retry-After header) or has a server error (5xx), so one
hiccup on page 4 doesn't throw away pages 1 to 3.
"""

import json
import logging
import time
from datetime import date

import httpx

from pipeline.collectors.chunks import chunks
from pipeline.errors import PermanentError, TemporaryError
from pipeline.retry import backoff_delay

log = logging.getLogger(__name__)

PER_PAGE = 100       # Clickwell caps this server-side; we follow next_page
MAX_PAGES = 200      # safety stop, in case the API ever loops
TIMEOUT_SECONDS = 30
REQUEST_ATTEMPTS = 5
MAX_RETRY_AFTER = 60


def _get_page(client, params, sleep):
    for attempt in range(1, REQUEST_ATTEMPTS + 1):
        try:
            response = client.get("/v1/conversions", params=params)
        except httpx.TransportError as exc:  # unreachable, timed out, reset
            reason = f"network error: {exc}"
        else:
            if response.status_code == 200:
                return response.json()
            if response.status_code in (401, 403):
                raise PermanentError(f"API key rejected ({response.status_code})")
            if response.status_code == 429:
                wait = min(float(response.headers.get("Retry-After", 5)), MAX_RETRY_AFTER)
                reason = "rate limited"
                log.info("Rate limited on page %s; waiting %.0fs as asked",
                         params["page"], wait)
                sleep(wait)
                continue  # being told to slow down isn't a failure
            if response.status_code >= 500:
                reason = f"server error {response.status_code}"
            else:
                raise PermanentError(
                    f"Clickwell returned {response.status_code}: {response.text[:300]}")
        if attempt < REQUEST_ATTEMPTS:
            delay = backoff_delay(attempt, base=1, maximum=20)
            log.info("Page %s: %s; retrying in %.1fs", params["page"], reason, delay)
            sleep(delay)
    raise TemporaryError(f"Page {params['page']} failed {REQUEST_ATTEMPTS} times: {reason}")


def collect(base_url: str, api_key: str, start: date, end: date,
            transport: httpx.BaseTransport | None = None,
            sleep=time.sleep) -> bytes:
    pages = []
    with httpx.Client(base_url=base_url, timeout=TIMEOUT_SECONDS, transport=transport,
                      headers={"X-Api-Key": api_key}) as client:
        for chunk_start, chunk_end in chunks(start, end):
            page = 1
            while page is not None:
                if len(pages) >= MAX_PAGES:
                    raise PermanentError(f"Stopped after {MAX_PAGES} pages")
                body = _get_page(client, {
                    "from": chunk_start.isoformat(), "to": chunk_end.isoformat(),
                    "page": page, "per_page": PER_PAGE,
                }, sleep)
                pages.append(body)
                page = body.get("next_page")

    total = sum(len(p.get("data", [])) for p in pages)
    log.info("Fetched %d page(s), %s conversions", len(pages), total)
    return json.dumps({"from": start.isoformat(), "to": end.isoformat(),
                       "pages": pages}).encode("utf-8")
