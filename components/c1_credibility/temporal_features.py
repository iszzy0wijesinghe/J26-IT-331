"""C1 soil-moisture history for c1_xgboost_v2_realistic.

Reference: feature/c1 2a2699f, datasets/features.py and configs/c1_labeling_v1.toml.
Use a complete as-of stream of accepted measurements in percentage points.
Represent known missing schedule slots with value_pct=None. A missing slot is
context only, never a fabricated observation or evidence event. Do not infer
a schedule from timestamp gaps. Include the preceding valid reading and the
entire trailing equal run even if they extend beyond the baseline window.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from statistics import fmean, pstdev
from typing import Final

from components.c1_credibility.feature_schema import C1FeatureRow

WINDOW_STEPS: Final = 12
MIN_HISTORY_STEPS: Final = 5
MIN_BASELINE_VALUES: Final = 3


def _utc(timestamp: datetime) -> datetime:
    if not isinstance(timestamp, datetime) or timestamp.utcoffset() is None:
        raise ValueError("Expected a timezone-aware datetime")
    return timestamp.astimezone(UTC)


def _identifier(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Stream identifiers must be nonblank strings")


@dataclass(frozen=True, slots=True, kw_only=True)
class MoistureStream:
    """Partition by sensor, source, experiment and calibration epoch."""

    zone_id: str
    device_id: str
    sensor_instance_id: str
    source_origin: str
    test_run_id: str | None
    calibration_version: str | None

    def __post_init__(self) -> None:
        for key in (self.zone_id, self.device_id, self.sensor_instance_id, self.source_origin):
            _identifier(key)
        for key in (self.test_run_id, self.calibration_version):
            if key is not None:
                _identifier(key)


@dataclass(frozen=True, slots=True, kw_only=True)
class MoistureSlot:
    """Local projection of eligible context, never a replacement for SensorObservation.

    available_at is when the value became usable by C1, including C4 acceptance.
    An explicit gap uses the time at which the gap became known. Preserve the
    original observation, its ID, receipt time and C4 linkage in the caller.
    """

    stream: MoistureStream
    observed_at: datetime
    available_at: datetime
    value_pct: float | None

    def __post_init__(self) -> None:
        if not isinstance(self.stream, MoistureStream):
            raise TypeError("Expected a MoistureStream")
        if _utc(self.available_at) < _utc(self.observed_at):
            raise ValueError("Availability precedes observation")
        value = self.value_pct
        if value is None:
            return
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("Expected numeric moisture or None")
        try:
            number = float(value)
        except OverflowError as exc:
            raise ValueError("Moisture must be finite") from exc
        if not isfinite(number):
            raise ValueError("Moisture must be finite")
        # Do not clip out-of-range readings: they may be the anomaly under study.
        object.__setattr__(self, "value_pct", number)


@dataclass(frozen=True, slots=True)
class TemporalFeatures:
    """Seven V2 inputs plus diagnostics excluded from the model vector."""

    value: float | None
    delta_prev_pct_per_min: float | None
    baseline_mean: float | None
    baseline_std: float | None
    value_minus_baseline: float | None
    stuck_run_len: int
    history_obs: int
    valid_baseline_count: int
    elapsed_seconds: float | None

    @property
    def history_sufficient(self) -> bool:
        """Only the historical part of the legacy context check."""
        return self.history_obs >= MIN_HISTORY_STEPS

    @property
    def temporal_ready(self) -> bool:
        """Still requires separate rain, neighbour, health and eligibility checks."""
        return self.history_sufficient and all(v is not None for v in self.as_features().values())

    def to_feature_row(self, other: Mapping[str, float | int | None]) -> C1FeatureRow:
        """Guard the history gate even if all 17 values happen to be numeric.

        Non-temporal context can still be missing. Check its eligibility and
        call model_vector() only after the remaining context gates pass.
        """
        if not self.temporal_ready:
            raise ValueError("Insufficient temporal context for C1 inference")
        fields = self.as_features()
        if fields.keys() & other.keys():
            raise ValueError("Other inputs cannot override temporal features")
        return C1FeatureRow({**fields, **other})

    def as_features(self) -> dict[str, float | int | None]:
        """Merge with the ten other inputs before constructing C1FeatureRow."""
        return {
            "value": self.value,
            "delta_prev_pct_per_min": self.delta_prev_pct_per_min,
            "baseline_mean": self.baseline_mean,
            "baseline_std": self.baseline_std,
            "value_minus_baseline": self.value_minus_baseline,
            "stuck_run_len": self.stuck_run_len,
            "history_obs": self.history_obs,
        }


def _rounded(value: float | None) -> float | None:
    if value is None:
        return None
    if not isfinite(value):
        raise ValueError("Non-finite derived feature")
    return round(value, 4)


def build_temporal_features(
    target: MoistureSlot,
    history: Iterable[MoistureSlot],
    *,
    as_of: datetime,
) -> TemporalFeatures:
    """Compute one immutable snapshot at the original decision cutoff.

    Supply eligible context only, with one slot per expected observation.
    Identical repeats collapse. Conflicting values at one instant require
    upstream resolution. Never pass a later replay clock for as_of.
    """
    cutoff = _utc(as_of)
    now = _utc(target.observed_at)
    if _utc(target.available_at) > cutoff:
        raise ValueError("Target unavailable at as_of")

    by_time: dict[datetime, float | None] = {}
    for item in history:
        if item.stream != target.stream:
            continue
        instant = _utc(item.observed_at)
        if instant >= now or _utc(item.available_at) > cutoff:
            continue
        if instant in by_time and by_time[instant] != item.value_pct:
            raise ValueError("Conflicting historical readings at the same instant")
        by_time[instant] = item.value_pct

    times = sorted(by_time)
    window = times[-WINDOW_STEPS:]
    past = [v for ts in window if (v := by_time[ts]) is not None]
    value = target.value_pct
    mean = std = difference = None
    if len(past) >= MIN_BASELINE_VALUES:
        mean = fmean(past)
        std = pstdev(past)
        if value is not None:
            difference = value - mean

    elapsed = delta = None
    for instant in reversed(times):
        previous = by_time[instant]
        if previous is not None:
            elapsed = (now - instant).total_seconds()
            if value is not None:
                delta = (value - previous) / (elapsed / 60.0)
            break

    run = 0
    if value is not None:
        run = 1
        for instant in reversed(times):
            if by_time[instant] != value:
                break
            run += 1

    return TemporalFeatures(
        value=value,
        delta_prev_pct_per_min=_rounded(delta),
        baseline_mean=_rounded(mean),
        baseline_std=_rounded(std),
        value_minus_baseline=_rounded(difference),
        stuck_run_len=run,
        history_obs=len(window),
        valid_baseline_count=len(past),
        elapsed_seconds=elapsed,
    )
