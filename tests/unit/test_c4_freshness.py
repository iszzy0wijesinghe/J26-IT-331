"""Unit tests for C4 freshness checking (Part 4)."""

from datetime import UTC, datetime, timedelta

from components.c4_trust.freshness import (
    FreshnessChecker,
    FreshnessPolicy,
    FreshnessStatus,
    RecoveryContext,
)

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


def checker(**kwargs) -> FreshnessChecker:
    return FreshnessChecker(FreshnessPolicy(**kwargs))


def test_fresh_packet_passes() -> None:
    c = checker()
    result = c.check(NOW - timedelta(seconds=60), at_time=NOW)
    assert result.fresh
    assert result.status is FreshnessStatus.FRESH
    assert result.age_seconds == 60


def test_boundary_age_passes() -> None:
    c = checker(max_age_seconds=300)
    result = c.check(NOW - timedelta(seconds=300), at_time=NOW)
    assert result.fresh


def test_stale_packet_rejected() -> None:
    c = checker(max_age_seconds=300)
    result = c.check(NOW - timedelta(seconds=301), at_time=NOW)
    assert not result.fresh
    assert result.status is FreshnessStatus.STALE
    assert "STALE_PACKET" in result.reason_codes


def test_future_within_skew_passes() -> None:
    c = checker(max_future_skew_seconds=30)
    result = c.check(NOW + timedelta(seconds=20), at_time=NOW)
    assert result.fresh


def test_future_beyond_skew_rejected() -> None:
    c = checker(max_future_skew_seconds=30)
    result = c.check(NOW + timedelta(seconds=31), at_time=NOW)
    assert not result.fresh
    assert result.status is FreshnessStatus.FUTURE
    assert "FUTURE_TIMESTAMP" in result.reason_codes


def test_missing_and_invalid_timestamp() -> None:
    c = checker()
    assert c.check(None, at_time=NOW).status is FreshnessStatus.INVALID
    naive = datetime(2026, 12, 15, 12, 0, 0)
    result = c.check(naive, at_time=NOW)
    assert result.status is FreshnessStatus.INVALID
    assert "TIMESTAMP_INVALID" in result.reason_codes


def _recovery(**overrides) -> RecoveryContext:
    kwargs = dict(
        recovery_request_id="REC-1",
        device_id="DEV-1",
        observed_not_before=NOW - timedelta(hours=2),
        observed_not_after=NOW - timedelta(hours=1),
        issued_at=NOW - timedelta(minutes=5),
    )
    kwargs.update(overrides)
    return RecoveryContext(**kwargs)


def test_authorized_recovery_allows_stale() -> None:
    c = checker(max_age_seconds=300)
    observed = NOW - timedelta(hours=1, seconds=30)
    result = c.check(
        observed, at_time=NOW, device_id="DEV-1", recovery_context=_recovery()
    )
    assert result.fresh
    assert result.status is FreshnessStatus.RECOVERY_AUTHORIZED
    assert result.is_recovery
    assert "AUTHORIZED_RECOVERY_REPLAY" in result.reason_codes


def test_stale_without_recovery_fails() -> None:
    c = checker()
    result = c.check(NOW - timedelta(hours=1), at_time=NOW)
    assert not result.fresh
    assert "STALE_PACKET" in result.reason_codes


def test_recovery_wrong_device_rejected() -> None:
    c = checker()
    result = c.check(
        NOW - timedelta(hours=1),
        at_time=NOW,
        device_id="DEV-2",
        recovery_context=_recovery(),
    )
    assert not result.fresh


def test_recovery_out_of_range_rejected() -> None:
    c = checker()
    result = c.check(
        NOW - timedelta(hours=5),
        at_time=NOW,
        device_id="DEV-1",
        recovery_context=_recovery(),
    )
    assert not result.fresh


def test_expired_recovery_context_rejected() -> None:
    c = checker(recovery_context_ttl_seconds=3600)
    ctx = _recovery(issued_at=NOW - timedelta(hours=2))
    result = c.check(
        NOW - timedelta(hours=1),
        at_time=NOW,
        device_id="DEV-1",
        recovery_context=ctx,
    )
    assert not result.fresh


def test_recovery_does_not_rescue_future() -> None:
    c = checker()
    result = c.check(
        NOW + timedelta(hours=1),
        at_time=NOW,
        device_id="DEV-1",
        recovery_context=_recovery(),
    )
    assert not result.fresh
    assert result.status is FreshnessStatus.FUTURE


def test_configurable_window() -> None:
    c = checker(max_age_seconds=10)
    assert not c.check(NOW - timedelta(seconds=11), at_time=NOW).fresh
    c2 = checker(max_age_seconds=3600)
    assert c2.check(NOW - timedelta(minutes=30), at_time=NOW).fresh
