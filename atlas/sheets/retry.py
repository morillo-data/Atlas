"""
atlas.sheets.retry — exponential backoff for Sheets API calls.

The Sheets API returns three classes of transient failure:
  - 429 Too Many Requests   (quota / rate limit)
  - 500 Internal Server     (rare)
  - 503 Service Unavailable (occasional)

We retry these with exponential backoff. Non-transient errors (400, 403,
404) are NOT retried — they indicate a programming bug, a permissions
issue, or a missing resource, none of which time will fix.
"""

from __future__ import annotations

import functools
import logging
import random
import time
from typing import Any, Callable, TypeVar

from googleapiclient.errors import HttpError

log = logging.getLogger(__name__)

T = TypeVar("T")

# Status codes that warrant a retry.
RETRYABLE_STATUSES = {429, 500, 503}

# Default policy.
MAX_ATTEMPTS = 5
BASE_DELAY = 0.5  # seconds
MAX_DELAY = 30.0  # seconds


def with_retry(
    max_attempts: int = MAX_ATTEMPTS,
    base_delay: float = BASE_DELAY,
    max_delay: float = MAX_DELAY,
) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorator: retry on transient Sheets API failures.

    Usage::

        @with_retry()
        def read_caja(self) -> float:
            ...
    """

    def decorator(fn: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            attempt = 0
            while True:
                attempt += 1
                try:
                    return fn(*args, **kwargs)
                except HttpError as err:
                    status = _status_code(err)
                    if status not in RETRYABLE_STATUSES:
                        # Non-retryable: re-raise immediately.
                        raise

                    if attempt >= max_attempts:
                        log.error(
                            "Retry budget exhausted for %s after %d attempts (status=%d)",
                            fn.__name__, attempt, status,
                        )
                        raise

                    delay = _compute_delay(attempt, base_delay, max_delay)
                    log.warning(
                        "Transient Sheets error (status=%d) in %s, attempt %d/%d, "
                        "retrying in %.2fs",
                        status, fn.__name__, attempt, max_attempts, delay,
                    )
                    time.sleep(delay)

        return wrapper

    return decorator


# ============================================================
# Internals
# ============================================================

def _status_code(err: HttpError) -> int:
    """Extract HTTP status code from a googleapiclient HttpError."""
    try:
        return int(err.resp.status)
    except (AttributeError, ValueError):
        return 0


def _compute_delay(attempt: int, base: float, cap: float) -> float:
    """Exponential backoff with full jitter.

    Jitter is essential when many clients (or many retries within one
    client) might collide. With full jitter, the retry distribution
    spreads evenly across [0, exp_delay].
    """
    exp_delay = min(cap, base * (2 ** (attempt - 1)))
    return random.uniform(0, exp_delay)
