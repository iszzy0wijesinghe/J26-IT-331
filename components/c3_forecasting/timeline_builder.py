"""Causal historical timeline construction for GeoNex C3."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from components.c3_forecasting.golden_reader import (
    GoldenRecord,
    validate_timestamp,
)
from shared.enums import SourceOrigin

TIMELINE_BUILDER_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class HistoricalPoint:
    """One historical sensor measurement."""

    event_id: str
    golden_observation_id: str

    zone_id: str
    sensor_instance_id: str
    device_id: str

    observed_at: datetime
    available_at: datetime
    stored_at: datetime

    value: float | None
    unit: str | None

    delta_t_seconds: float
    age_seconds: float

    is_missing: bool
    is_estimated: bool

    quality_score: float | None

    trust_label: str
    credibility_label: str
    recovery_provenance: str

    source_origin: SourceOrigin

    c4_assessment_id: str
    c1_assessment_id: str
    c2_recovery_event_id: str | None


@dataclass(frozen=True, slots=True)
class SensorHistory:
    """Chronological measurements from one sensor."""

    zone_id: str
    sensor_instance_id: str
    source_origin: SourceOrigin

    points: tuple[HistoricalPoint, ...]

    @property
    def total_points(self) -> int:
        return len(self.points)

    @property
    def eligible_points(self) -> int:
        return sum(not point.is_missing for point in self.points)

    @property
    def missing_points(self) -> int:
        return sum(point.is_missing for point in self.points)

    @property
    def eligible_fraction(self) -> float:

        if not self.points:
            return 0.0

        return self.eligible_points / self.total_points

    @property
    def latest_eligible_point(
        self,
    ) -> HistoricalPoint | None:

        for point in reversed(self.points):
            if not point.is_missing:
                return point

        return None

    @property
    def duration_seconds(self) -> float:

        if len(self.points) < 2:
            return 0.0

        return (self.points[-1].observed_at - self.points[0].observed_at).total_seconds()


@dataclass(frozen=True, slots=True)
class HistoricalTimeline:
    """Versioned historical evidence available at a forecast origin."""

    forecast_origin: datetime
    builder_version: str

    histories: tuple[SensorHistory, ...]

    excluded_future_count: int
    excluded_source_count: int
    duplicate_count: int
    conflict_count: int

    @property
    def zones(self) -> tuple[str, ...]:

        return tuple(sorted({history.zone_id for history in self.histories}))

    @property
    def total_points(self) -> int:

        return sum(history.total_points for history in self.histories)

    @property
    def eligible_points(self) -> int:

        return sum(history.eligible_points for history in self.histories)

    @property
    def missing_points(self) -> int:

        return sum(history.missing_points for history in self.histories)

    def get_sensor_history(
        self,
        zone_id: str,
        sensor_instance_id: str,
        source_origin: SourceOrigin,
    ) -> SensorHistory | None:

        for history in self.histories:
            if (
                history.zone_id == zone_id
                and history.sensor_instance_id == sensor_instance_id
                and history.source_origin == source_origin
            ):
                return history

        return None


class HistoricalTimelineBuilder:
    """Build causal, source-separated sensor histories."""

    def build(
        self,
        records: Iterable[GoldenRecord],
        *,
        forecast_origin: datetime,
        source_origins: Iterable[SourceOrigin],
    ) -> HistoricalTimeline:

        validate_timestamp(
            forecast_origin,
            "forecast_origin",
        )

        allowed_origins = {SourceOrigin(origin) for origin in source_origins}

        if not allowed_origins:
            raise ValueError("At least one source origin is required")

        grouped = defaultdict(list)

        excluded_future_count = 0
        excluded_source_count = 0
        duplicate_count = 0
        conflict_count = 0

        events = defaultdict(list)

        for record in records:
            if record.source_origin not in allowed_origins:
                excluded_source_count += 1
                continue

            if not record.is_available_as_of(forecast_origin):
                excluded_future_count += 1
                continue

            events[record.event_id].append(record)

        unique_records = []

        for candidates in events.values():
            first = candidates[0]

            if any(candidate != first for candidate in candidates[1:]):
                # Conflicting records sharing an event ID
                # must not be silently accepted.
                conflict_count += len(candidates)
                continue

            duplicate_count += len(candidates) - 1

            unique_records.append(first)

        logical_groups = defaultdict(list)

        for record in unique_records:
            observation = record.observation

            logical_key = (
                record.source_origin,
                observation.zone_id,
                observation.sensor_instance_id,
                observation.observed_at,
            )

            logical_groups[logical_key].append(record)

        for candidates in logical_groups.values():
            candidates.sort(
                key=lambda record: (
                    record.observation.available_at,
                    record.stored_at,
                    record.event_id,
                )
            )

            selected = candidates[-1]

            first_observation = candidates[0].observation

            has_conflict = any(
                (
                    candidate.observation.value != first_observation.value
                    or candidate.observation.unit != first_observation.unit
                    or candidate.is_eligible != candidates[0].is_eligible
                    or candidate.observation.trust_label != first_observation.trust_label
                    or candidate.observation.credibility_label
                    != first_observation.credibility_label
                )
                for candidate in candidates[1:]
            )

            if has_conflict:
                # Preserve the timestamp as degraded
                # evidence rather than choosing a value
                # without authoritative resolution.
                conflict_count += len(candidates)

            else:
                duplicate_count += len(candidates) - 1

            observation = selected.observation

            group_key = (
                observation.zone_id,
                observation.sensor_instance_id,
                selected.source_origin,
            )

            grouped[group_key].append((selected, has_conflict))

        histories = []

        for group_key, candidates in sorted(grouped.items()):
            zone_id, sensor_id, origin = group_key

            candidates.sort(
                key=lambda item: (
                    item[0].observation.observed_at,
                    item[0].event_id,
                )
            )

            points = []

            previous_time = None

            for record, has_conflict in candidates:
                observation = record.observation

                current_time = observation.observed_at

                delta_t_seconds = (
                    0.0 if previous_time is None else (current_time - previous_time).total_seconds()
                )

                age_seconds = (forecast_origin - current_time).total_seconds()

                eligible = record.is_eligible and not has_conflict

                point = HistoricalPoint(
                    event_id=record.event_id,
                    golden_observation_id=(observation.golden_observation_id),
                    zone_id=zone_id,
                    sensor_instance_id=sensor_id,
                    device_id=observation.device_id,
                    observed_at=current_time,
                    available_at=observation.available_at,
                    stored_at=record.stored_at,
                    value=(observation.value if eligible else None),
                    unit=observation.unit,
                    delta_t_seconds=delta_t_seconds,
                    age_seconds=age_seconds,
                    is_missing=not eligible,
                    is_estimated=observation.is_estimated,
                    quality_score=observation.quality_score,
                    trust_label=observation.trust_label.value,
                    credibility_label=(observation.credibility_label.value),
                    recovery_provenance=(observation.recovery_provenance.value),
                    source_origin=origin,
                    c4_assessment_id=(observation.c4_assessment_id),
                    c1_assessment_id=(observation.c1_assessment_id),
                    c2_recovery_event_id=(observation.c2_recovery_event_id),
                )

                points.append(point)

                previous_time = current_time

            histories.append(
                SensorHistory(
                    zone_id=zone_id,
                    sensor_instance_id=sensor_id,
                    source_origin=origin,
                    points=tuple(points),
                )
            )

        return HistoricalTimeline(
            forecast_origin=forecast_origin,
            builder_version=(TIMELINE_BUILDER_VERSION),
            histories=tuple(histories),
            excluded_future_count=(excluded_future_count),
            excluded_source_count=(excluded_source_count),
            duplicate_count=duplicate_count,
            conflict_count=conflict_count,
        )
