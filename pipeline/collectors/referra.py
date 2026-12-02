"""Scrapes Referra, a JavaScript single-page portal with no export button.

The scraper reads the transactions table page by page, the way a person
would. It finds elements by their labels and visible text (Referra has no
stable IDs) and waits for the data to load instead of assuming it's there.
"""

import json
import logging
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

log = logging.getLogger(__name__)

TIMEOUT_MS = 30_000
MAX_PAGES = 100


class CollectorError(Exception):
    pass


def _wait_for_results(page, expected_page: int):
    """The table is replaced by a spinner on every load, so waiting for the
    pager to reappear means the new data is on screen, never stale data."""
    page.wait_for_selector(".results .page-info, .results .error")
    error = page.locator(".results .error")
    if error.count():
        raise CollectorError(f"Portal error: {error.inner_text()}")
    info = page.locator(".results .page-info").inner_text()
    match = re.search(r"Page (\d+) of (\d+)", info)
    if not match:
        raise CollectorError(f"Unexpected pager text: {info!r}")
    current, total = int(match[1]), int(match[2])
    if current != expected_page:
        raise CollectorError(f"Expected page {expected_page}, portal shows {current}")
    return total


def collect(base_url: str, email: str, password: str, window_days: int) -> bytes:
    executable = os.environ.get("CHROMIUM_EXECUTABLE") or None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=executable,
                                    args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page()
            page.set_default_timeout(TIMEOUT_MS)

            log.info("Logging in to %s", base_url)
            page.goto(f"{base_url}/login")
            page.get_by_label("Email").fill(email)
            page.get_by_label("Password").fill(password)
            page.get_by_role("button", name="Sign in").click()
            try:
                page.wait_for_url("**/app/reports", timeout=10_000)
            except PlaywrightTimeout:
                message = page.locator(".msg").inner_text().strip()
                raise CollectorError(f"Login failed: {message or 'no response'}")

            # The page starts loading a default report on its own. Let that
            # finish first: if we click Apply while it's still in flight, its
            # late response can overwrite our results (a real race condition
            # in this portal, caught by the page-number check below).
            page.wait_for_selector(".results .page-info, .results .error")

            # The account's timezone decides how times are displayed and
            # which day a date filter means, so read it from the page.
            tz_name = page.locator(".tz-note .tz").inner_text().strip()
            tz = ZoneInfo(tz_name)
            end = datetime.now(tz).date()
            start = end - timedelta(days=window_days - 1)
            log.info("Account timezone %s; range %s to %s", tz_name, start, end)

            page.get_by_label("From").fill(start.isoformat())
            page.get_by_label("To").fill(end.isoformat())
            page.get_by_role("button", name="Apply").click()
            total_pages = _wait_for_results(page, 1)

            headers = page.locator(".rf-table thead th").all_inner_texts()
            rows = []
            for number in range(1, total_pages + 1):
                if number > MAX_PAGES:
                    raise CollectorError(f"Stopped after {MAX_PAGES} pages")
                if number > 1:
                    page.get_by_role("button", name="Next").click()
                    _wait_for_results(page, number)
                for tr in page.locator(".rf-table tbody tr").all():
                    rows.append(tr.locator("td").all_inner_texts())
                log.info("Read page %d of %d", number, total_pages)

            return json.dumps({
                "account_timezone": tz_name,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "pages": total_pages,
                "headers": headers,
                "rows": rows,
            }, ensure_ascii=False).encode("utf-8")
        except PlaywrightTimeout as exc:
            raise CollectorError(f"Timed out waiting for the portal: {exc}") from exc
        finally:
            browser.close()
