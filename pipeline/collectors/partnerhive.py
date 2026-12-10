"""Logs into the Partnerhive portal with a real browser and downloads
the conversion export, the same way a person would.

Partnerhive's report page is sometimes very slow or briefly down (503);
those raise TemporaryError so the run is retried. A rejected login or a
refused date range raise PermanentError: retrying won't fix them.
"""

import logging
import os
from datetime import date

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from pipeline.collectors.chunks import chunks, join_csv
from pipeline.errors import PermanentError, SourceError, TemporaryError

log = logging.getLogger(__name__)

TIMEOUT_MS = 30_000
REPORT_OUTCOMES = "#report-filters, #login-error, #service-error"


def _check_page(page):
    """Raise the right error if the page that loaded is an error page."""
    if page.locator("#service-error").count():
        raise TemporaryError("Partnerhive is temporarily unavailable (503)")
    if page.locator("#login-error").count():
        raise PermanentError("Login rejected: check the username and password.")


def collect(base_url: str, username: str, password: str,
            start: date, end: date) -> bytes:
    """Return the raw CSV bytes for the given date range."""
    executable = os.environ.get("CHROMIUM_EXECUTABLE") or None

    with sync_playwright() as p:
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
            # Wait for whichever comes back: the report, a login error,
            # or an outage page. Never assume the happy path.
            page.wait_for_selector(REPORT_OUTCOMES)
            _check_page(page)

            parts = []
            for chunk_start, chunk_end in chunks(start, end):
                log.info("Running report %s to %s", chunk_start, chunk_end)
                page.fill("#start", chunk_start.isoformat())
                page.fill("#end", chunk_end.isoformat())
                page.click("#run-report")
                page.wait_for_selector("#row-count, #report-error, #service-error")
                _check_page(page)
                if page.locator("#report-error").count():
                    message = page.inner_text("#report-error")
                    raise PermanentError(f"Portal refused the report: {message}")
                log.info("Portal shows: %s", page.inner_text("#row-count"))

                with page.expect_download() as download_info:
                    page.click("#export-csv")
                with open(download_info.value.path(), "rb") as f:
                    parts.append(f.read())
            return join_csv(parts)
        except SourceError:
            raise
        except PlaywrightTimeout as exc:
            raise TemporaryError(f"Timed out waiting for the portal: "
                                 f"{str(exc).splitlines()[0]}") from exc
        except PlaywrightError as exc:  # e.g. connection refused
            raise TemporaryError(f"Browser error: {str(exc).splitlines()[0]}") from exc
        finally:
            browser.close()
