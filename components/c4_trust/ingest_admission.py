"""Bounded, process-local C4 ingestion rate limiting."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from math import ceil
from threading import Lock
from time import monotonic

BindingKey = tuple[str, str, str]


@dataclass(frozen=True)
class IngestRatePolicy:
    window_seconds: int = 60
    per_device_limit: int = 60
    global_limit: int = 600

    def __post_init__(self) -> None:
        if (
            type(self.window_seconds) is not int
            or not 1 <= self.window_seconds <= 3600
        ):
            raise ValueError("Invalid rate limit window")

        if (
            type(self.per_device_limit) is not int
            or type(self.global_limit) is not int
            or not 1 <= self.per_device_limit
            <= self.global_limit <= 100_000
        ):
            raise ValueError("Invalid ingestion rate limits")


@dataclass(frozen=True)
class AdmissionDecision:
    allowed: bool
    retry_after_seconds: int = 0


class SlidingWindowIngestLimiter:
    """Thread-safe admission control for authenticated bindings.

    This limiter is local to one application process.
    It does not replace distributed gateway rate limiting.
    """

    def __init__(
        self,
        policy: IngestRatePolicy | None = None,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.policy = policy or IngestRatePolicy()
        self._clock = clock
        self._lock = Lock()

        self._events: deque[
            tuple[float, BindingKey]
        ] = deque()

        self._bindings: dict[
            BindingKey, deque[float]
        ] = {}

    def admit(
        self,
        key: BindingKey,
    ) -> AdmissionDecision:

        with self._lock:
            now = self._clock()
            window = self.policy.window_seconds
            cutoff = now - window

            while (
                self._events
                and self._events[0][0] <= cutoff
            ):
                _, expired_key = self._events.popleft()

                history = self._bindings[expired_key]
                history.popleft()

                if not history:
                    del self._bindings[expired_key]

            history = self._bindings.get(key)
            waits = []

            if len(self._events) >= self.policy.global_limit:
                waits.append(
                    self._events[0][0] + window - now
                )

            if (
                history is not None
                and len(history) >= self.policy.per_device_limit
            ):
                waits.append(
                    history[0] + window - now
                )

            if waits:
                return AdmissionDecision(
                    allowed=False,
                    retry_after_seconds=max(
                        1, ceil(max(waits))
                    ),
                )

            if history is None:
                history = deque()
                self._bindings[key] = history

            history.append(now)
            self._events.append((now, key))

            return AdmissionDecision(allowed=True)
