"""Retry with exponential backoff and jitter.

Attempt 1 fails -> wait ~base, attempt 2 fails -> wait ~2x base, and so on.
Jitter (a random part of the wait) stops many clients that failed together
from all retrying at the same instant.
"""

import logging
import random
import time
from typing import Callable, TypeVar

from pipeline.errors import SourceError

log = logging.getLogger(__name__)
T = TypeVar("T")


class RetriesExhausted(Exception):
    def __init__(self, attempts: int, last: Exception):
        super().__init__(f"Gave up after {attempts} attempts: {last}")
        self.attempts = attempts
        self.last = last


def backoff_delay(attempt: int, base: float, maximum: float) -> float:
    """Full-jitter backoff: a random wait up to base * 2^(attempt-1)."""
    return random.uniform(base / 2, min(maximum, base * 2 ** (attempt - 1)))


def with_retries(fn: Callable[[], T], *, attempts: int = 3, base_delay: float = 10,
                 max_delay: float = 120, label: str = "",
                 sleep: Callable[[float], None] = time.sleep) -> tuple[T, int]:
    """Run fn, retrying only errors marked retryable.

    Returns (result, attempts used). Permanent errors and unexpected
    exceptions (bugs) are raised immediately, without retrying.
    """
    for attempt in range(1, attempts + 1):
        try:
            return fn(), attempt
        except SourceError as exc:
            if not exc.retryable:
                exc.attempts = attempt
                raise
            if attempt == attempts:
                raise RetriesExhausted(attempt, exc) from exc
            delay = backoff_delay(attempt, base_delay, max_delay)
            log.warning("%s attempt %d/%d failed (%s). Retrying in %.0fs.",
                        label, attempt, attempts, exc, delay)
            sleep(delay)
    raise AssertionError("unreachable")
