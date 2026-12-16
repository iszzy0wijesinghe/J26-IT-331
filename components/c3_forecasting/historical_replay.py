"""Retrospective environmental history replay for GeoNex C3."""

import hashlib
import json
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from components.c3_forecasting.external_evidence import (
    ExternalIngestionResult,
    ExternalMeasurementStatus,
    ExternalObservation,
)
from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from components.c3_forecasting.replay_config import (
    ReplayConfig,
    load_replay_config,
)
from shared.enums import SourceOrigin


@dataclass(frozen=True, slots=True)
class ReplayPoint:
    """An external observation with assumed availability."""

    observation: ExternalObservation

    assumed_available_at: datetime

    @property
    def observed_at(self) -> datetime:

        return self.observation.observed_at

    @property
    def value(self) -> float | None:

        if not self.observation.is_eligible_for_research:
            return None

        return self.observation.normalized_value

    @property
    def is_eligible(self) -> bool:

        return self.value is not None


@dataclass(frozen=True, slots=True)
class ReplaySensorHistory:
    """Historical evidence for one external sensor."""

    zone_id: str

    sensor_instance_id: str

    device_id: str

    family: str

    canonical_unit: str

    calibration_version: str

    points: tuple[ReplayPoint, ...]

    @property
    def eligible_points(self) -> tuple[ReplayPoint, ...]:

        return tuple(point for point in self.points if point.is_eligible)

    @property
    def eligible_count(self) -> int:

        return len(self.eligible_points)

    @property
    def unavailable_count(self) -> int:

        return len(self.points) - self.eligible_count

    @property
    def latest_eligible_point(self) -> ReplayPoint | None:

        return next(
            (point for point in reversed(self.points) if point.is_eligible),
            None,
        )


@dataclass(frozen=True, slots=True)
class ReplaySnapshot:
    """Historical research snapshot at one forecast origin."""

    forecast_origin: datetime

    history_start: datetime

    replay_version: str

    replay_policy_sha256: str

    availability_policy: str

    assumed_delay_seconds: int

    dataset_ids: tuple[str, ...]

    source_file_hashes: tuple[str, ...]

    histories: tuple[ReplaySensorHistory, ...]

    source_origin: SourceOrigin = SourceOrigin.EXTERNAL

    assessment_context: str = "RETROSPECTIVE"

    production_approval: bool = False

    @property
    def total_points(self) -> int:

        return sum(len(history.points) for history in self.histories)

    @property
    def eligible_points(self) -> int:

        return sum(history.eligible_count for history in self.histories)

    @property
    def zones(self) -> tuple[str, ...]:

        return tuple(sorted({history.zone_id for history in self.histories}))

    def get_history(
        self,
        zone_id: str,
        sensor_instance_id: str,
    ) -> ReplaySensorHistory | None:

        return next(
            (
                history
                for history in self.histories
                if (history.zone_id == zone_id and history.sensor_instance_id == sensor_instance_id)
            ),
            None,
        )

    def summary(self) -> dict:

        return {
            "forecast_origin": (self.forecast_origin.isoformat()),
            "history_start": (self.history_start.isoformat()),
            "replay_version": self.replay_version,
            "replay_policy_sha256": (self.replay_policy_sha256),
            "availability_policy": (self.availability_policy),
            "assumed_delay_seconds": (self.assumed_delay_seconds),
            "dataset_ids": list(self.dataset_ids),
            "zones": list(self.zones),
            "sensor_histories": len(self.histories),
            "total_points": self.total_points,
            "eligible_points": self.eligible_points,
            "unavailable_points": (self.total_points - self.eligible_points),
            "source_origin": self.source_origin.value,
            "assessment_context": (self.assessment_context),
            "production_approval": False,
        }


class HistoricalReplayEngine:
    """Build indexed retrospective historical evidence."""

    def __init__(
        self,
        results: Iterable[ExternalIngestionResult],
        config: ReplayConfig | None = None,
    ) -> None:

        self.config = config if config is not None else load_replay_config()

        policy_bytes = json.dumps(
            self.config.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

        self.policy_sha256 = hashlib.sha256(policy_bytes).hexdigest()

        results = tuple(results)

        if not results:
            raise ValueError("External ingestion results are required")

        registry_hashes = {result.registry_sha256 for result in results}

        if len(registry_hashes) != 1:
            raise ValueError("All external datasets must use the same research registry snapshot")

        self.dataset_ids = tuple(sorted({result.dataset_id for result in results}))

        self.source_file_hashes = tuple(sorted({result.source_file_sha256 for result in results}))

        self.registry_sha256 = next(iter(registry_hashes))

        grouped = defaultdict(list)

        identities = set()

        timestamp_keys = set()

        metadata = {}

        delay = timedelta(seconds=self.config.assumed_availability_delay_seconds)

        for result in results:
            if result.source_origin != SourceOrigin.EXTERNAL:
                raise ValueError("Only external research evidence is supported")

            for observation in result.observations:
                self._validate_observation(
                    observation,
                    result,
                )

                if observation.observation_id in identities:
                    raise ValueError("Duplicate external observation identity")

                identities.add(observation.observation_id)

                key = (
                    observation.zone_id,
                    observation.sensor_instance_id,
                )

                sensor_metadata = (
                    observation.device_id,
                    observation.family,
                    observation.canonical_unit,
                    observation.registry_version,
                    observation.calibration_version,
                )

                if key in metadata and metadata[key] != sensor_metadata:
                    raise ValueError(f"Incompatible sensor metadata for {key}")

                metadata[key] = sensor_metadata

                if observation.status == ExternalMeasurementStatus.CONFLICT:
                    raise ValueError("Resolve quarantined duplicate timestamps before replay")

                timestamp_key = (
                    *key,
                    observation.observed_at,
                )

                if timestamp_key in timestamp_keys:
                    raise ValueError("Conflicting sensor timestamp across external datasets")

                timestamp_keys.add(timestamp_key)

                grouped[key].append(
                    ReplayPoint(
                        observation=observation,
                        assumed_available_at=(observation.observed_at + delay),
                    )
                )

        self._points = {}

        self._timestamps = {}

        for key, points in grouped.items():
            ordered = tuple(
                sorted(
                    points,
                    key=lambda point: point.observed_at,
                )
            )

            self._points[key] = ordered

            self._timestamps[key] = tuple(point.observed_at for point in ordered)

    @staticmethod
    def _validate_observation(
        observation: ExternalObservation,
        result: ExternalIngestionResult,
    ) -> None:

        if observation.source_origin != SourceOrigin.EXTERNAL:
            raise ValueError("Invalid observation source")

        if observation.dataset_id != result.dataset_id:
            raise ValueError("Observation dataset identity mismatch")

        if observation.source_file_sha256 != result.source_file_sha256:
            raise ValueError("Observation source checksum mismatch")

        if observation.imported_at != result.imported_at:
            raise ValueError("Observation import timestamp mismatch")

        validate_timestamp(
            observation.observed_at,
            "observed_at",
        )

        validate_timestamp(
            observation.imported_at,
            "imported_at",
        )

        if observation.observed_at > observation.imported_at:
            raise ValueError("Observation occurs after import")

        value = observation.normalized_value

        if observation.status == ExternalMeasurementStatus.OBSERVED:
            if value is None or isinstance(value, bool) or not math.isfinite(value):
                raise ValueError("Eligible observation must be finite")

        elif value is not None:
            raise ValueError("Unavailable observation contains a value")

    def snapshot(
        self,
        forecast_origin: datetime,
        *,
        zone_ids: Iterable[str] | None = None,
    ) -> ReplaySnapshot:
        """Reconstruct only historically available inputs."""

        validate_timestamp(
            forecast_origin,
            "forecast_origin",
        )

        origin = forecast_origin.astimezone(UTC)

        history_start = origin - timedelta(seconds=self.config.lookback_seconds)

        latest_allowed = origin - timedelta(seconds=self.config.assumed_availability_delay_seconds)

        selected_zones = None if zone_ids is None else set(zone_ids)

        histories = []

        for key in sorted(self._points):
            zone_id, sensor_id = key

            if selected_zones is not None and zone_id not in selected_zones:
                continue

            timestamps = self._timestamps[key]

            points = self._points[key]

            left = bisect_left(
                timestamps,
                history_start,
            )

            right = bisect_right(
                timestamps,
                latest_allowed,
            )

            selected = points[left:right]

            if not selected:
                continue

            observation = selected[0].observation

            histories.append(
                ReplaySensorHistory(
                    zone_id=zone_id,
                    sensor_instance_id=sensor_id,
                    device_id=observation.device_id,
                    family=observation.family,
                    canonical_unit=(observation.canonical_unit),
                    calibration_version=(observation.calibration_version),
                    points=selected,
                )
            )

        return ReplaySnapshot(
            forecast_origin=origin,
            history_start=history_start,
            replay_version=self.config.replay_version,
            replay_policy_sha256=self.policy_sha256,
            availability_policy=(self.config.availability_policy),
            assumed_delay_seconds=(self.config.assumed_availability_delay_seconds),
            dataset_ids=self.dataset_ids,
            source_file_hashes=self.source_file_hashes,
            histories=tuple(histories),
        )

    def target_candidates(
        self,
        zone_id: str,
        sensor_instance_id: str,
        *,
        start_time: datetime,
        end_time: datetime,
    ) -> tuple[ReplayPoint, ...]:
        """Return candidate targets within an inclusive window."""

        validate_timestamp(
            start_time,
            "start_time",
        )

        validate_timestamp(
            end_time,
            "end_time",
        )

        if start_time > end_time:
            raise ValueError("Invalid target search window")

        key = (
            zone_id,
            sensor_instance_id,
        )

        timestamps = self._timestamps.get(
            key,
            (),
        )

        points = self._points.get(
            key,
            (),
        )

        left = bisect_left(
            timestamps,
            start_time,
        )

        right = bisect_right(
            timestamps,
            end_time,
        )

        return points[left:right]

    def generate_origins(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
    ) -> tuple[datetime, ...]:
        """Generate configurable replay origins."""

        validate_timestamp(
            start_time,
            "start_time",
        )

        validate_timestamp(
            end_time,
            "end_time",
        )

        current = start_time.astimezone(UTC)

        end = end_time.astimezone(UTC)

        if current >= end:
            raise ValueError("Invalid replay origin range")

        stride = timedelta(seconds=self.config.origin_stride_seconds)

        origins = []

        while current < end:
            if len(origins) >= self.config.maximum_origins:
                raise ValueError("Replay origin limit exceeded")

            origins.append(current)

            current += stride

        return tuple(origins)
