"""Scrapes Referra, a JavaScript single-page portal with no export button.

The scraper reads the transactions table page by page, the way a person
would. It finds elements by their labels and visible text (Referra has no
stable IDs) and waits for the data to load instead of assuming it's there.

Referra sometimes signs you out mid-session. When that happens the scraper
signs in again and re-reads the table from the start (rows can shift
between pages while new transactions arrive, so resuming halfway risks
missing rows). Any row read twice is dropped later, during ingestion.
"""

import json
import logging
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from pipeline.collectors.chunks import chunks
from pipeline.errors import PermanentError, SourceError, TemporaryError

log = logging.getLogger(__name__)

TIMEOUT_MS = 30_000
MAX_PAGES = 100
MAX_SIGN_INS = 4
LOADED = ".results .page-info, .results .error, form.signin"


class SessionExpired(Exception):
    pass


def _sign_in(page, base_url, email, password):
    page.goto(f"{base_url}/login")
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()
    try:
        page.wait_for_url("**/app/reports", timeout=10_000)
    except PlaywrightTimeout:
        message = page.locator(".msg").inner_text().strip()
        if message:
            raise PermanentError(f"Login failed: {message}")
        raise TemporaryError("Login did not complete in time")


def _wait_for_results(page, expected_page: int) -> int:
    """The table is replaced by a spinner on every load, so waiting for the
    pager to reappear means the new data is on screen, never stale data."""
    page.wait_for_selector(LOADED)
    if page.locator("form.signin").count():
        raise SessionExpired()
    error = page.locator(".results .error")
    if error.count():
        raise TemporaryError(f"Portal error: {error.inner_text()}")
    info = page.locator(".results .page-info").inner_text()
    match = re.search(r"Page (\d+) of (\d+)", info)
    if not match:
        raise PermanentError(f"Unexpected pager text: {info!r} (layout changed?)")
    current, total = int(match[1]), int(match[2])
    if current != expected_page:
        raise TemporaryError(f"Expected page {expected_page}, portal shows {current}")
    return total


def _read_table(page, window_days):
    """One full pass over the table. Returns (timezone, start, end, headers, rows)."""
    # The page starts loading a default report on its own. Let that
    # finish first: if we click Apply while it's still in flight, its
    # late response can overwrite our results (a real race condition
    # in this portal, caught by the page-number check).
    page.wait_for_selector(LOADED)
    if page.locator("form.signin").count():
        raise SessionExpired()

    # The account's timezone decides how times are displayed and which
    # day a date filter means, so read it from the page every time.
    tz_name = page.locator(".tz-note .tz").inner_text().strip()
    tz = ZoneInfo(tz_name)
    end = datetime.now(tz).date()
    start = end - timedelta(days=window_days - 1)

    headers, rows = None, []
    for chunk_start, chunk_end in chunks(start, end):
        page.get_by_label("From").fill(chunk_start.isoformat())
        page.get_by_label("To").fill(chunk_end.isoformat())
        page.get_by_role("button", name="Apply").click()
        total_pages = _wait_for_results(page, 1)
        if total_pages > MAX_PAGES:
            raise PermanentError(f"{total_pages} pages is more than the {MAX_PAGES} limit")
        if headers is None:
            headers = page.locator(".rf-table thead th").all_inner_texts()
        for number in range(1, total_pages + 1):
            if number > 1:
                page.get_by_role("button", name="Next").click()
                _wait_for_results(page, number)
            for tr in page.locator(".rf-table tbody tr").all():
                rows.append(tr.locator("td").all_inner_texts())
            log.info("%s to %s: read page %d of %d", chunk_start, chunk_end,
                     number, total_pages)
    return tz_name, start, end, headers, rows


def collect(base_url: str, email: str, password: str, window_days: int) -> bytes:
    executable = os.environ.get("CHROMIUM_EXECUTABLE") or None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=executable,
                                    args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page()
            page.set_default_timeout(TIMEOUT_MS)

            for sign_in in range(1, MAX_SIGN_INS + 1):
                log.info("Signing in to %s (sign-in %d)", base_url, sign_in)
                _sign_in(page, base_url, email, password)
                try:
                    tz_name, start, end, headers, rows = _read_table(page, window_days)
                    break
                except SessionExpired:
                    log.info("Session expired mid-read; signing in again "
                             "and re-reading from page 1.")
            else:
                raise TemporaryError(f"Session expired {MAX_SIGN_INS} times in a row")

            log.info("Account timezone %s; %s to %s; %d rows", tz_name, start, end, len(rows))
            return json.dumps({
                "account_timezone": tz_name,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "sign_ins": sign_in,
                "headers": headers,
                "rows": rows,
            }, ensure_ascii=False).encode("utf-8")
        except SourceError:
            raise
        except PlaywrightTimeout as exc:
            raise TemporaryError(f"Timed out waiting for the portal: "
                                 f"{str(exc).splitlines()[0]}") from exc
        except PlaywrightError as exc:
            raise TemporaryError(f"Browser error: {str(exc).splitlines()[0]}") from exc
        finally:
            browser.close()
