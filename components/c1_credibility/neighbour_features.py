"""As-of soil-moisture neighbour inputs for c1_xgboost_v2_realistic.

Reference: feature/c1 2a2699f, datasets/neighbours.py and c1_labeling_v1.toml.
Use percentage points, C4-eligible data and a trusted, target-specific topology.
The upstream adapter owns physical probe independence, comparable depth, units,
and the topology effective at the decision time. Never infer approval from data.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import isfinite
from statistics import fmean, median, pstdev
from typing import Final

from components.c1_credibility.temporal_features import (
    MIN_BASELINE_VALUES,
    WINDOW_STEPS,
    MoistureSlot,
    MoistureStream,
)

# Provisional training defaults, not field-validated operating limits.
RISE_DETECT_PCT: Final = 1.5
MIN_FRESH: Final = 2
MAX_AGE_MULTIPLIER: Final = 2
TRAINING_INTERVAL: Final = timedelta(seconds=300)


@dataclass(frozen=True, slots=True)
class NeighbourTopology:
    """Snapshot supplied by the approved sensor registry for one target."""

    target: MoistureStream
    neighbours: tuple[MoistureStream, ...]
    interval: timedelta = TRAINING_INTERVAL

    def __post_init__(self) -> None:
        if not isinstance(self.target, MoistureStream):
            raise TypeError("Expected a moisture target")
        if not isinstance(self.interval, timedelta) or self.interval <= timedelta(0):
            raise ValueError("Expected a positive reporting interval")
        if self.interval > timedelta.max // MAX_AGE_MULTIPLIER:
            raise ValueError("Reporting interval is too large")
        peers = tuple(self.neighbours)
        object.__setattr__(self, "neighbours", peers)
        seen = {self.target.sensor_instance_id}
        for peer in peers:
            if not isinstance(peer, MoistureStream):
                raise TypeError("Expected a moisture neighbour")
            if peer.sensor_instance_id in seen:
                raise ValueError("Target or duplicate probe in topology")
            seen.add(peer.sensor_instance_id)
            if peer.zone_id != self.target.zone_id:
                raise ValueError("Cross-zone topology")
            if (peer.source_origin, peer.test_run_id) != (
                self.target.source_origin,
                self.target.test_run_id,
            ):
                raise ValueError("Mixed provenance in topology")


@dataclass(frozen=True, slots=True)
class NeighbourFeatures:
    """Five model features and immutable diagnostics for the context policy."""

    n_neighbours_fresh: int
    neighbour_consensus_change: float | None
    target_minus_consensus: float | None
    neighbour_change_spread: float | None
    neighbour_rise_agree_frac: float | None
    contributors: tuple[str, ...]
    insufficient_history: tuple[str, ...]
    missing: tuple[str, ...]
    stale: tuple[str, ...]
    unavailable: tuple[str, ...]

    @property
    def n_with_change(self) -> int:
        return len(self.contributors)

    @property
    def neighbour_ready(self) -> bool:
        """Local completeness only. The assessment service owns shared context status."""
        return (
            self.n_neighbours_fresh >= MIN_FRESH
            and self.n_with_change >= 2
            and self.target_minus_consensus is not None
        )

    def as_features(self) -> dict[str, float | int | None]:
        """Model columns 10 through 14, excluding all diagnostics."""
        return {
            "n_neighbours_fresh": self.n_neighbours_fresh,
            "neighbour_consensus_change": self.neighbour_consensus_change,
            "target_minus_consensus": self.target_minus_consensus,
            "neighbour_change_spread": self.neighbour_change_spread,
            "neighbour_rise_agree_frac": self.neighbour_rise_agree_frac,
        }


def _put(series: dict[datetime, float | None], item: MoistureSlot) -> None:
    instant = item.observed_at.astimezone(UTC)
    if instant in series and series[instant] != item.value_pct:
        raise ValueError("Conflicting moisture values for one stream and instant")
    series[instant] = item.value_pct


def _change(series: dict[datetime, float | None], instant: datetime) -> float | None:
    # Do not use the rounded temporal.value_minus_baseline for this calculation.
    value = series[instant]
    prior = sorted(t for t in series if t < instant)[-WINDOW_STEPS:]
    valid = [v for t in prior if (v := series[t]) is not None]
    if value is None or len(valid) < MIN_BASELINE_VALUES:
        return None
    change = value - fmean(valid)
    if not isfinite(change):
        raise ValueError("Non-finite moisture change")
    return change


def _rounded(value: float | None) -> float | None:
    if value is None:
        return None
    if not isfinite(value):
        raise ValueError("Non-finite neighbour statistic")
    return round(value, 4)


def build_neighbour_features(
    target: MoistureSlot,
    current: Iterable[MoistureSlot],
    history: Iterable[MoistureSlot],
    *,
    topology: NeighbourTopology,
    as_of: datetime,
) -> NeighbourFeatures:
    """Build features without promoting historical values to current readings.

    Supply eligible current candidates separately from prior slots, including
    the target's history. For each approved peer use the latest visible candidate.
    A visible explicit None prevents fallback. Supply known missing history slots
    as None, as in temporal_features. Set available_at to actual C1 eligibility
    time and as_of to the original decision cutoff, including during replay.
    """
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("Expected a timezone-aware decision cutoff")
    cutoff = as_of.astimezone(UTC)
    now = target.observed_at.astimezone(UTC)
    if target.stream != topology.target:
        raise ValueError("Topology does not belong to target")
    if target.available_at.astimezone(UTC) > cutoff:
        raise ValueError("Target unavailable at decision cutoff")

    streams = (target.stream, *topology.neighbours)
    series: dict[MoistureStream, dict[datetime, float | None]] = {s: {} for s in streams}
    _put(series[target.stream], target)
    latest: dict[MoistureStream, datetime] = {}
    unavailable = set()
    for item in current:
        stream = item.stream
        if stream == target.stream or stream not in series:
            continue
        instant = item.observed_at.astimezone(UTC)
        if instant > now or item.available_at.astimezone(UTC) > cutoff:
            # Do not disclose future or late records in the diagnostics.
            continue
        _put(series[stream], item)
        if stream not in latest or instant > latest[stream]:
            latest[stream] = instant

    for item in history:
        if item.stream not in series or item.available_at.astimezone(UTC) > cutoff:
            continue
        instant = item.observed_at.astimezone(UTC)
        if instant <= now:
            _put(series[item.stream], item)

    changes: list[float] = []
    contributors: list[str] = []
    insufficient: list[str] = []
    missing: list[str] = []
    stale: list[str] = []
    max_age = topology.interval * MAX_AGE_MULTIPLIER
    for peer in topology.neighbours:
        name = peer.sensor_instance_id
        instant = latest.get(peer)
        if instant is None:
            unavailable.add(name)
        elif series[peer][instant] is None:
            missing.append(name)
        elif now - instant > max_age:
            stale.append(name)
        else:
            change = _change(series[peer], instant)
            if change is None:
                insufficient.append(name)
            else:
                changes.append(change)
                contributors.append(name)

    consensus = median(changes) if changes else None
    spread = pstdev(changes) if len(changes) >= 2 else None
    agreement = sum(c >= RISE_DETECT_PCT for c in changes) / len(changes) if changes else None
    own = _change(series[target.stream], now)
    difference = own - consensus if own is not None and consensus is not None else None
    return NeighbourFeatures(
        n_neighbours_fresh=len(changes) + len(insufficient),
        neighbour_consensus_change=_rounded(consensus),
        target_minus_consensus=_rounded(difference),
        neighbour_change_spread=_rounded(spread),
        neighbour_rise_agree_frac=_rounded(agreement),
        contributors=tuple(contributors),
        insufficient_history=tuple(insufficient),
        missing=tuple(missing),
        stale=tuple(stale),
        unavailable=tuple(sorted(unavailable)),
    )
