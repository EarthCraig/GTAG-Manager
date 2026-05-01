"""Rate limiting and retry helpers for the GTM API.

GTM's documented quota is 0.25 QPS averaged over a rolling 100s window. A
sliding-window log (not a token bucket) is used so we cannot legally burst
25 calls in <1s and trip 403s for the rest of the window.
"""

from __future__ import annotations

import json
import random
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from googleapiclient.errors import HttpError

_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


class DailyQuotaExceededError(Exception):
    """Raised when GTM returns 403 dailyLimitExceeded.

    The daily project quota resets at midnight Pacific. There is nothing the
    client can do but stop and try again tomorrow.
    """

    def __init__(
        self,
        message: str = (
            "GTM daily quota exceeded. The project-level limit (10K calls/day) "
            "resets at midnight Pacific. Retry tomorrow."
        ),
    ) -> None:
        super().__init__(message)


class SlidingWindowLimiter:
    """Thread-safe sliding-window rate limiter.

    Maintains a deque of timestamps for calls made within the last
    `window_seconds`. `acquire()` evicts expired entries; if the deque is
    full, it sleeps until the oldest entry is about to expire, then
    re-checks. The new timestamp is appended after the wait.
    """

    def __init__(
        self,
        max_calls: int = 25,
        window_seconds: float = 100.0,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_calls <= 0:
            raise ValueError("max_calls must be positive")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self._time = time_fn
        self._sleep = sleep_fn
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._time()
                cutoff = now - self.window_seconds
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()
                if len(self._timestamps) < self.max_calls:
                    self._timestamps.append(now)
                    return
                wait = self._timestamps[0] + self.window_seconds - now
            if wait > 0:
                self._sleep(wait)


def _parse_http_error_reason(error: HttpError) -> str | None:
    content = getattr(error, "content", None)
    if content is None:
        return None
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8")
        except UnicodeDecodeError:
            return None
    try:
        body = json.loads(content)
    except (ValueError, TypeError):
        return None
    try:
        return body["error"]["errors"][0]["reason"]
    except (KeyError, IndexError, TypeError):
        return None


def _http_error_status(error: HttpError) -> int | None:
    resp = getattr(error, "resp", None)
    status = getattr(resp, "status", None)
    if status is None:
        return None
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def with_retry(
    fn: Callable[[], Any],
    *,
    max_retries: int = 5,
    base_delay: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] | None = None,
) -> Any:
    """Call `fn` with exponential-backoff retry on transient GTM errors.

    Retried: HttpError status in {429, 500, 502, 503, 504}, or status 403
    with reason `userRateLimitExceeded`.
    Not retried: status 403 with reason `dailyLimitExceeded` (raises
    DailyQuotaExceededError). All other HttpErrors and non-HttpError
    exceptions propagate as-is.
    """

    jitter = rng if rng is not None else random.random
    attempt = 0
    while True:
        try:
            return fn()
        except HttpError as error:
            status = _http_error_status(error)
            reason = _parse_http_error_reason(error)

            if status == 403 and reason == "dailyLimitExceeded":
                raise DailyQuotaExceededError() from error

            retryable = status in _RETRYABLE_STATUSES or (
                status == 403 and reason == "userRateLimitExceeded"
            )
            if not retryable:
                raise
            if attempt >= max_retries:
                raise

            delay = base_delay * (2**attempt) + jitter()
            sleep_fn(delay)
            attempt += 1
