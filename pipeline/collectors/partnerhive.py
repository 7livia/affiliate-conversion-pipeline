"""Logs into the Partnerhive portal with a real browser and downloads
the conversion export, the same way a person would."""

import logging
import os
from datetime import date

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

log = logging.getLogger(__name__)

TIMEOUT_MS = 30_000


class CollectorError(Exception):
    pass


def collect(base_url: str, username: str, password: str,
            start: date, end: date) -> bytes:
    """Return the raw CSV bytes for the given date range."""
    # Optional: use an installed Chrome instead of Playwright's own Chromium.
    executable = os.environ.get("CHROMIUM_EXECUTABLE") or None

    with sync_playwright() as p:
        # --disable-dev-shm-usage avoids crashes from Docker's small shared memory.
        browser = p.chromium.launch(headless=True, executable_path=executable,
                                    args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page(accept_downloads=True)
            page.set_default_timeout(TIMEOUT_MS)

            log.info("Logging in to %s", base_url)
            page.goto(f"{base_url}/login")
            page.fill("#username", username)
            page.fill("#password", password)
            page.click("#login-submit")
            page.wait_for_load_state()
            if page.locator("#login-error").count():
                raise CollectorError("Login rejected: check the username and password.")

            log.info("Running report %s to %s", start, end)
            page.fill("#start", start.isoformat())
            page.fill("#end", end.isoformat())
            page.click("#run-report")
            page.wait_for_selector("#row-count, #report-error")
            if page.locator("#report-error").count():
                message = page.inner_text("#report-error")
                raise CollectorError(f"Portal refused the report: {message}")
            log.info("Portal shows: %s", page.inner_text("#row-count"))

            with page.expect_download() as download_info:
                page.click("#export-csv")
            path = download_info.value.path()
            with open(path, "rb") as f:
                return f.read()
        except PlaywrightTimeout as exc:
            raise CollectorError(f"Timed out waiting for the portal: {exc}") from exc
        finally:
            browser.close()
