"""Tests for SlidingWindowLimiter and with_retry."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
from googleapiclient.errors import HttpError

from gtm_agent.rate_limit import (
    DailyQuotaExceededError,
    SlidingWindowLimiter,
    with_retry,
)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_http_error(status: int, reason: str | None = None) -> HttpError:
    resp = Mock()
    resp.status = status
    resp.reason = "error"
    if reason is not None:
        body = {"error": {"errors": [{"reason": reason, "message": reason}]}}
    else:
        body = {"error": {"errors": [{"message": "boom"}]}}
    content = json.dumps(body).encode("utf-8")
    return HttpError(resp, content)


def test_allows_n_calls_within_window():
    clock = FakeClock()
    sleep_calls: list[float] = []

    limiter = SlidingWindowLimiter(
        max_calls=5,
        window_seconds=10.0,
        time_fn=clock.time,
        sleep_fn=sleep_calls.append,
    )

    for _ in range(5):
        limiter.acquire()
        clock.advance(0.1)

    assert sleep_calls == []


def test_blocks_n_plus_one():
    clock = FakeClock(start=0.0)
    sleep_calls: list[float] = []

    def sleep_fn(seconds: float) -> None:
        sleep_calls.append(seconds)
        clock.advance(seconds)

    limiter = SlidingWindowLimiter(
        max_calls=5,
        window_seconds=10.0,
        time_fn=clock.time,
        sleep_fn=sleep_fn,
    )

    for _ in range(5):
        limiter.acquire()
        clock.advance(1.0)

    limiter.acquire()

    assert len(sleep_calls) == 1
    assert sleep_calls[0] == pytest.approx(5.0)


def test_old_timestamps_evicted():
    clock = FakeClock(start=0.0)
    sleep_calls: list[float] = []

    limiter = SlidingWindowLimiter(
        max_calls=5,
        window_seconds=10.0,
        time_fn=clock.time,
        sleep_fn=sleep_calls.append,
    )

    for _ in range(5):
        limiter.acquire()
        clock.advance(1.0)

    clock.advance(20.0)

    limiter.acquire()
    assert sleep_calls == []


def test_with_retry_retries_on_429():
    sleep_calls: list[float] = []
    rng_values = iter([0.1, 0.2, 0.3, 0.4, 0.5])

    error = _make_http_error(429)
    fn = Mock(side_effect=[error, error, 42])

    result = with_retry(
        fn,
        max_retries=5,
        base_delay=1.0,
        sleep_fn=sleep_calls.append,
        rng=lambda: next(rng_values),
    )

    assert result == 42
    assert fn.call_count == 3
    assert sleep_calls == [pytest.approx(1.1), pytest.approx(2.2)]


def test_with_retry_raises_daily_quota():
    sleep_calls: list[float] = []
    error = _make_http_error(403, reason="dailyLimitExceeded")
    fn = Mock(side_effect=error)

    with pytest.raises(DailyQuotaExceededError):
        with_retry(
            fn,
            max_retries=5,
            base_delay=1.0,
            sleep_fn=sleep_calls.append,
            rng=lambda: 0.0,
        )

    assert fn.call_count == 1
    assert sleep_calls == []


def test_with_retry_retries_user_rate_limit():
    sleep_calls: list[float] = []
    error = _make_http_error(403, reason="userRateLimitExceeded")
    fn = Mock(side_effect=[error, "ok"])

    result = with_retry(
        fn,
        max_retries=5,
        base_delay=1.0,
        sleep_fn=sleep_calls.append,
        rng=lambda: 0.0,
    )

    assert result == "ok"
    assert fn.call_count == 2
    assert len(sleep_calls) == 1


def test_with_retry_passes_through_other_errors():
    sleep_calls: list[float] = []
    error = _make_http_error(400, reason="badRequest")
    fn = Mock(side_effect=error)

    with pytest.raises(HttpError):
        with_retry(
            fn,
            max_retries=5,
            base_delay=1.0,
            sleep_fn=sleep_calls.append,
            rng=lambda: 0.0,
        )

    assert fn.call_count == 1
    assert sleep_calls == []


def test_with_retry_gives_up_after_max_retries():
    sleep_calls: list[float] = []
    error = _make_http_error(503)
    fn = Mock(side_effect=error)

    with pytest.raises(HttpError):
        with_retry(
            fn,
            max_retries=2,
            base_delay=1.0,
            sleep_fn=sleep_calls.append,
            rng=lambda: 0.0,
        )

    assert fn.call_count == 3
    assert len(sleep_calls) == 2


def test_with_retry_passes_through_non_http_error():
    sleep_calls: list[float] = []
    fn = Mock(side_effect=ValueError("nope"))

    with pytest.raises(ValueError):
        with_retry(
            fn,
            max_retries=5,
            base_delay=1.0,
            sleep_fn=sleep_calls.append,
            rng=lambda: 0.0,
        )

    assert fn.call_count == 1
    assert sleep_calls == []
