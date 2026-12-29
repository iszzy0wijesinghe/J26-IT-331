"""As-of rainfall context for c1_xgboost_v2_realistic.

Reference: feature/c1 2a2699f, datasets/rainfall.py and datasets/features.py.
Input is accepted, calibrated, non-overlapping interval depth in mm. Never
supply cumulative counters, rates, unverified packets or synthetic gap fills.
The caller selects the approved gauge and the actual training-grid endpoint.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import Final

STEP: Final = timedelta(minutes=5)
RAIN_THRESHOLD_MM: Final = 0.05
CAP: Final = 288
WINDOWS: Final = (3, 12, 36)


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Expected a timezone-aware timestamp")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class RainStream:
    """One approved gauge, source, calibration and experiment partition."""

    zone_id: str
    device_id: str
    sensor_instance_id: str
    source_origin: str
    test_run_id: str | None
    calibration_version: str | None

    def __post_init__(self) -> None:
        required = (self.zone_id, self.device_id, self.sensor_instance_id, self.source_origin)
        optional = (self.test_run_id, self.calibration_version)
        for name in (*required, *(item for item in optional if item is not None)):
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Rain stream identifiers must be nonblank strings")


@dataclass(frozen=True, slots=True, kw_only=True)
class RainInterval:
    """Depth over (start, end]. available_at includes receipt and eligibility delays."""

    stream: RainStream
    start: datetime
    end: datetime
    available_at: datetime
    amount_mm: float | None

    def __post_init__(self) -> None:
        if not isinstance(self.stream, RainStream):
            raise TypeError("Expected a RainStream")
        start, end, available = map(_utc, (self.start, self.end, self.available_at))
        if not start < end <= available:
            raise ValueError("Expected start < end <= available_at")
        amount = self.amount_mm
        if amount is None:
            return
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise TypeError("Expected numeric interval depth or None")
        try:
            amount = float(amount)
        except OverflowError as exc:
            raise ValueError("Rainfall depth too large") from exc
        if not isfinite(amount) or amount < 0:
            raise ValueError("Expected a finite nonnegative rainfall depth")
        object.__setattr__(self, "amount_mm", amount)


@dataclass(frozen=True, slots=True)
class RainfallFeatures:
    """V2 inputs and separate diagnostics for interpreting the legacy cap."""

    rain_15m_mm: float | None
    rain_1h_mm: float | None
    rain_3h_mm: float | None
    steps_since_rain: int
    qualifying_rain_found: bool
    missing_steps_scanned: int

    @property
    def rain_available(self) -> bool:
        """Legacy context gate: all 12 most recent slots present."""
        return self.rain_1h_mm is not None

    @property
    def windows_complete(self) -> bool:
        return self.rain_3h_mm is not None

    @property
    def recency_uncertain(self) -> bool:
        """A missing step could hide a more recent qualifying event."""
        return self.missing_steps_scanned > 0

    def as_features(self) -> dict[str, float | int | None]:
        """Only these four fields may enter the model. Keep diagnostics separately."""
        return {
            "rain_15m_mm": self.rain_15m_mm,
            "rain_1h_mm": self.rain_1h_mm,
            "rain_3h_mm": self.rain_3h_mm,
            "steps_since_rain": self.steps_since_rain,
        }


def _slots(
    stream: RainStream, history: Iterable[RainInterval], target: datetime, cutoff: datetime
) -> list[float | None]:
    """Build newest-first slots. No interpolation, splitting or zero padding."""
    lower = target - (CAP + 1) * STEP
    unique: dict[tuple[datetime, datetime], float | None] = {}
    for item in history:
        if item.stream != stream or _utc(item.available_at) > cutoff:
            continue
        start, end = _utc(item.start), _utc(item.end)
        if end > target or end <= lower:
            continue
        key = (start, end)
        if key in unique and unique[key] != item.amount_mm:
            raise ValueError("Conflicting totals for the same rain interval")
        unique[key] = item.amount_mm

    slots: list[float | None] = [None] * (CAP + 1)
    previous_end = None
    cursor = None
    total = 0.0
    for (start, end), amount in sorted(unique.items()):
        if previous_end is not None and start < previous_end:
            raise ValueError("Overlapping rain intervals")
        previous_end = end
        index = (target - end) // STEP
        right = target - index * STEP
        left = right - STEP
        if start == left:
            cursor = left
            total = 0.0
        if amount is None or start < left or start != cursor:
            cursor = None
            continue
        total += amount
        if not isfinite(total):
            raise ValueError("Rainfall slot overflow")
        cursor = end
        if end == right:
            slots[index] = total
    return slots


def _window(slots: list[float | None], count: int) -> float | None:
    total = 0.0
    for amount in reversed(slots[:count]):
        if amount is None:
            return None
        total += amount
    if not isfinite(total):
        raise ValueError("Rainfall window overflow")
    return round(total, 4)


def build_rainfall_features(
    stream: RainStream,
    history: Iterable[RainInterval],
    *,
    target_at: datetime,
    as_of: datetime,
) -> RainfallFeatures:
    """Compute at the target observation time using only data known at as_of.

    Supply up to 289 five-minute depths ending at target_at. Shorter intervals
    must exactly tile each slot. Off-grid intervals are never apportioned.
    A gap means an unknown total. Legacy recency skips unknowns and returns
    288 if no depth exceeds 0.05 mm. That sentinel does not establish dryness.
    Record recency_uncertain for context policy before inference.
    """
    if not isinstance(stream, RainStream):
        raise TypeError("Expected a RainStream")
    target, cutoff = _utc(target_at), _utc(as_of)
    if target > cutoff:
        raise ValueError("Target is later than the decision cutoff")
    slots = _slots(stream, history, target, cutoff)
    missing = 0
    steps = CAP
    found = False
    for index, amount in enumerate(slots):
        if amount is None:
            missing += 1
        elif amount > RAIN_THRESHOLD_MM:
            steps = index
            found = True
            break
    short, hour, long = (_window(slots, count) for count in WINDOWS)
    return RainfallFeatures(
        rain_15m_mm=short,
        rain_1h_mm=hour,
        rain_3h_mm=long,
        steps_since_rain=steps,
        qualifying_rain_found=found,
        missing_steps_scanned=missing,
    )
