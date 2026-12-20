"""Freshness verification for GeoNex C4 telemetry (Part 4).

Compares the authenticated device timestamp (``observed_at`` inside the
signed packet) against trusted gateway UTC time.

Policy (all configurable — no frozen thresholds are assumed by the
research docs):

- ``max_age_seconds``: maximum accepted age of a packet. Proposed
  development default: 300 s (5 minutes), appropriate for the fastest
  GeoNex reporting modes; operators should align it with the slowest
  legitimate reporting interval plus margin.
- ``max_future_skew_seconds``: tolerated device-clock lead. Proposed
  default: 30 s, consistent with the certificate validity skew already
  used in the CA.

Authorized historical recovery (C2 SD replay / backup): a packet whose
``observed_at`` is older than ``max_age_seconds`` may still pass freshness
ONLY when presented with a ``RecoveryContext`` that binds the recovery to
a specific device, an authorized observed-time range, and a fresh
authentication context. The historical timestamp is retained; this is
not a blanket freshness bypass. Recovery contexts themselves expire
(``recovery_context_ttl_seconds``, proposed default 24 h).

Clock quality: low-cost IoT clocks drift. The skew/age windows are the
protocol's accounting for drift; callers may record clock_uncertainty_ms
from the shared telemetry contract as additional evidence but it is not
required for this check.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


class FreshnessStatus(StrEnum):
    FRESH = "FRESH"
    STALE = "STALE"
    FUTURE = "FUTURE"
    RECOVERY_AUTHORIZED = "RECOVERY_AUTHORIZED"
    INVALID = "INVALID"


@dataclass(frozen=True)
class FreshnessPolicy:
    max_age_seconds: float = 300.0
    max_future_skew_seconds: float = 30.0
    recovery_context_ttl_seconds: float = 86_400.0

    def __post_init__(self) -> None:
        if self.max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        if self.max_future_skew_seconds < 0:
            raise ValueError("max_future_skew_seconds must be >= 0")
        if self.recovery_context_ttl_seconds <= 0:
            raise ValueError("recovery_context_ttl_seconds must be positive")


@dataclass(frozen=True)
class RecoveryContext:
    """Authorized C2 recovery binding for historical telemetry.

    Issued by the recovery workflow (C2/Core), consumed by the C4 gate.
    ``observed_not_before``/``observed_not_after`` bound the historical
    range the device is authorized to report; ``issued_at`` bounds how
    long the authorization itself remains usable.
    """

    recovery_request_id: str
    device_id: str
    observed_not_before: datetime
    observed_not_after: datetime
    issued_at: datetime

    def __post_init__(self) -> None:
        for name in (
            "observed_not_before",
            "observed_not_after",
            "issued_at",
        ):
            value = getattr(self, name)
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
        if self.observed_not_after < self.observed_not_before:
            raise ValueError("observed range is inverted")


@dataclass(frozen=True)
class FreshnessResult:
    status: FreshnessStatus
    reason_codes: tuple[str, ...]
    age_seconds: float | None
    is_recovery: bool = False

    @property
    def fresh(self) -> bool:
        return self.status in (
            FreshnessStatus.FRESH,
            FreshnessStatus.RECOVERY_AUTHORIZED,
        )


class FreshnessChecker:
    """Evaluates packet freshness against trusted gateway time."""

    def __init__(self, policy: FreshnessPolicy | None = None) -> None:
        self.policy = policy or FreshnessPolicy()

    def check(
        self,
        observed_at: datetime | None,
        *,
        at_time: datetime | None = None,
        device_id: str | None = None,
        recovery_context: RecoveryContext | None = None,
    ) -> FreshnessResult:
        """Check freshness. Never raises; invalid input fails closed."""
        now = at_time or datetime.now(UTC)
        if now.tzinfo is None or now.utcoffset() is None:
            now = now.replace(tzinfo=UTC)
        now = now.astimezone(UTC)

        if observed_at is None:
            return FreshnessResult(
                FreshnessStatus.INVALID, ("MISSING_TIMESTAMP",), None
            )
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            return FreshnessResult(
                FreshnessStatus.INVALID, ("TIMESTAMP_INVALID",), None
            )
        observed_at = observed_at.astimezone(UTC)

        age = (now - observed_at).total_seconds()

        # Future timestamp beyond permitted skew.
        if age < -self.policy.max_future_skew_seconds:
            return FreshnessResult(
                FreshnessStatus.FUTURE, ("FUTURE_TIMESTAMP",), age
            )

        if age <= self.policy.max_age_seconds:
            return FreshnessResult(FreshnessStatus.FRESH, (), age)

        # Stale: only an authorized, in-range, unexpired recovery context
        # can rescue it.
        if recovery_context is not None and self._recovery_valid(
            recovery_context,
            observed_at=observed_at,
            device_id=device_id,
            now=now,
        ):
            return FreshnessResult(
                FreshnessStatus.RECOVERY_AUTHORIZED,
                ("AUTHORIZED_RECOVERY_REPLAY",),
                age,
                is_recovery=True,
            )

        return FreshnessResult(FreshnessStatus.STALE, ("STALE_PACKET",), age)

    def _recovery_valid(
        self,
        ctx: RecoveryContext,
        *,
        observed_at: datetime,
        device_id: str | None,
        now: datetime,
    ) -> bool:
        if device_id is not None and ctx.device_id != device_id:
            return False
        if not (ctx.observed_not_before <= observed_at <= ctx.observed_not_after):
            return False
        age_of_context = (now - ctx.issued_at).total_seconds()
        return 0 <= age_of_context <= self.policy.recovery_context_ttl_seconds
