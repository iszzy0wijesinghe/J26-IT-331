"""Tests for bounded C4 ingestion admission."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from components.c4_trust.ingest_admission import (
    IngestRatePolicy,
    SlidingWindowIngestLimiter,
)

KEY_A = ("SIMULATED", "DEVICE-A", "Z01")
KEY_B = ("SIMULATED", "DEVICE-B", "Z01")


class FakeClock:

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_limiter(clock, per_device=2, global_limit=4):
    return SlidingWindowIngestLimiter(
        IngestRatePolicy(
            window_seconds=60,
            per_device_limit=per_device,
            global_limit=global_limit,
        ),
        clock=clock,
    )


def test_device_limit():
    clock = FakeClock()
    limiter = make_limiter(clock)

    assert limiter.admit(KEY_A).allowed
    assert limiter.admit(KEY_A).allowed

    denied = limiter.admit(KEY_A)

    assert not denied.allowed
    assert denied.retry_after_seconds == 60


def test_independent_device_limits():
    clock = FakeClock()
    limiter = make_limiter(clock)

    assert limiter.admit(KEY_A).allowed
    assert limiter.admit(KEY_A).allowed
    assert not limiter.admit(KEY_A).allowed

    assert limiter.admit(KEY_B).allowed


def test_global_limit():
    clock = FakeClock()
    limiter = make_limiter(clock)

    for key in (KEY_A, KEY_A, KEY_B, KEY_B):
        assert limiter.admit(key).allowed

    key_c = ("SIMULATED", "DEVICE-C", "Z01")

    assert not limiter.admit(key_c).allowed


def test_window_expiry():
    clock = FakeClock()
    limiter = make_limiter(clock)

    assert limiter.admit(KEY_A).allowed
    assert limiter.admit(KEY_A).allowed

    clock.advance(59)

    denied = limiter.admit(KEY_A)

    assert not denied.allowed
    assert denied.retry_after_seconds == 1

    clock.advance(1)

    assert limiter.admit(KEY_A).allowed


def test_denied_requests_do_not_extend_window():
    clock = FakeClock()
    limiter = make_limiter(clock)

    assert limiter.admit(KEY_A).allowed
    assert limiter.admit(KEY_A).allowed

    for _ in range(5):
        clock.advance(10)
        assert not limiter.admit(KEY_A).allowed

    clock.advance(10)

    assert limiter.admit(KEY_A).allowed


def test_combined_limits_use_longer_wait():
    clock = FakeClock()
    limiter = make_limiter(clock, global_limit=3)

    assert limiter.admit(KEY_B).allowed

    clock.advance(10)

    assert limiter.admit(KEY_A).allowed
    assert limiter.admit(KEY_A).allowed

    clock.advance(10)

    denied = limiter.admit(KEY_A)

    assert not denied.allowed
    assert denied.retry_after_seconds == 50


def test_normal_emergency_traffic_allowed():
    clock = FakeClock()

    limiter = SlidingWindowIngestLimiter(
        clock=clock,
    )

    for _ in range(120):
        assert limiter.admit(KEY_A).allowed
        clock.advance(5)


def test_inactive_bindings_removed():
    clock = FakeClock()
    limiter = make_limiter(clock)

    assert limiter.admit(KEY_A).allowed

    clock.advance(60)

    assert limiter.admit(KEY_B).allowed

    assert KEY_A not in limiter._bindings


def test_denied_bindings_do_not_grow_memory():
    clock = FakeClock()

    limiter = make_limiter(
        clock,
        per_device=1,
        global_limit=1,
    )

    assert limiter.admit(KEY_A).allowed

    for index in range(100):
        key = ("SIMULATED", f"DEVICE-{index}", "Z01")
        assert not limiter.admit(key).allowed

    assert len(limiter._bindings) == 1
    assert len(limiter._events) == 1


def test_concurrent_requests_respect_device_limit():
    clock = FakeClock()

    limiter = make_limiter(
        clock,
        per_device=5,
        global_limit=10,
    )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _: limiter.admit(KEY_A),
                range(40),
            )
        )

    assert sum(result.allowed for result in results) == 5


def test_concurrent_requests_respect_global_limit():
    clock = FakeClock()

    limiter = make_limiter(
        clock,
        per_device=5,
        global_limit=10,
    )

    keys = [
        ("SIMULATED", f"DEVICE-{index}", "Z01")
        for index in range(40)
    ]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(limiter.admit, keys))

    assert sum(result.allowed for result in results) == 10


@pytest.mark.parametrize(
    "settings",
    [
        {"window_seconds": 0},
        {"window_seconds": -1},
        {"window_seconds": 1.5},
        {"per_device_limit": 0},
        {"global_limit": 0},
        {"per_device_limit": 601},
        {"global_limit": 100_001},
        {"per_device_limit": True},
    ],
)
def test_invalid_policy_rejected(settings):
    with pytest.raises(ValueError):
        IngestRatePolicy(**settings)
