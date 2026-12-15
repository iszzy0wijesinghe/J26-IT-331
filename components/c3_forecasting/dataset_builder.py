"""Leakage-controlled sensor forecasting datasets for GeoNex C3."""

import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from components.c3_forecasting.cross_sensor_config import (
    CrossSensorConfig,
)
from components.c3_forecasting.cross_sensor_features import (
    CrossSensorFeatureEngineer,
)
from components.c3_forecasting.dataset_config import (
    DatasetConfig,
    load_dataset_config,
)
from components.c3_forecasting.feature_config import (
    FeatureConfig,
)
from components.c3_forecasting.feature_engineering import (
    EnvironmentalFeatureEngineer,
    FeatureValue,
)
from components.c3_forecasting.golden_reader import (
    GoldenRecord,
    validate_timestamp,
)
from components.c3_forecasting.missingness_engine import (
    MissingnessEngine,
)
from components.c3_forecasting.reporting_schedule import (
    ReportingSchedule,
)
from components.c3_forecasting.sensor_registry import (
    InvalidMeasurementError,
    SensorRegistry,
    UnknownSensorError,
    UnsupportedUnitError,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalPoint,
    HistoricalTimelineBuilder,
)
from shared.enums import SourceOrigin


@dataclass(frozen=True, slots=True)
class TrainingExample:
    """One supervised sensor forecasting example."""

    zone_id: str

    sensor_instance_id: str

    family: str

    canonical_unit: str

    source_origin: SourceOrigin

    forecast_origin: datetime

    target_at: datetime

    target_available_at: datetime

    target_stored_at: datetime

    horizon_seconds: int

    features: dict[str, FeatureValue]

    target_value: float

    input_event_ids: tuple[str, ...]

    target_event_id: str

    dataset_version: str

    feature_version: str

    registry_version: str

    calibration_version: str

    cross_sensor_version: str | None


@dataclass(frozen=True, slots=True)
class TrainingDataset:
    """Collection of supervised training examples."""

    dataset_version: str

    label_cutoff: datetime

    source_origin: SourceOrigin

    examples: tuple[TrainingExample, ...]

    skipped_reasons: dict[str, int]

    @property
    def total_examples(self) -> int:

        return len(self.examples)

    @property
    def zones(self) -> tuple[str, ...]:

        return tuple(sorted({example.zone_id for example in self.examples}))

    @property
    def families(self) -> tuple[str, ...]:

        return tuple(sorted({example.family for example in self.examples}))

    @property
    def horizons(self) -> tuple[int, ...]:

        return tuple(sorted({example.horizon_seconds for example in self.examples}))

    def summary(self) -> dict:

        return {
            "dataset_version": self.dataset_version,
            "source_origin": self.source_origin.value,
            "label_cutoff": (self.label_cutoff.isoformat()),
            "total_examples": self.total_examples,
            "zones": list(self.zones),
            "families": list(self.families),
            "horizons_seconds": list(self.horizons),
            "examples_by_family": dict(Counter(example.family for example in self.examples)),
            "examples_by_horizon": dict(
                Counter(example.horizon_seconds for example in self.examples)
            ),
            "skipped_reasons": (self.skipped_reasons),
        }


def generate_forecast_origins(
    *,
    start_time: datetime,
    end_time: datetime,
    stride_seconds: int,
    maximum_origins: int,
) -> tuple[datetime, ...]:
    """Generate chronological historical forecast origins."""

    validate_timestamp(
        start_time,
        "start_time",
    )

    validate_timestamp(
        end_time,
        "end_time",
    )

    if start_time >= end_time:
        raise ValueError("Start time must precede end time")

    if stride_seconds <= 0:
        raise ValueError("Stride must be positive")

    if maximum_origins <= 0:
        raise ValueError("maximum_origins must be positive")

    stride = timedelta(seconds=stride_seconds)

    origins = []

    current = start_time

    while current < end_time:
        if len(origins) >= maximum_origins:
            raise ValueError("Forecast origin limit exceeded. Process a smaller historical window.")

        origins.append(current)

        current += stride

    return tuple(origins)


class HistoricalDatasetBuilder:
    """Build causal sensor forecasting training examples."""

    def __init__(
        self,
        registry: SensorRegistry,
        config: DatasetConfig | None = None,
        feature_config: FeatureConfig | None = None,
        cross_sensor_config: CrossSensorConfig | None = None,
    ) -> None:

        self.registry = registry

        self.config = config if config is not None else load_dataset_config()

        self.timeline_builder = HistoricalTimelineBuilder()

        self.feature_engineer = EnvironmentalFeatureEngineer(
            registry=registry,
            config=feature_config,
        )

        if self.config.lookback_seconds < max(self.feature_engineer.config.rolling_windows_seconds):
            raise ValueError("Dataset lookback must cover all configured feature windows")

        self.cross_sensor_engineer = (
            CrossSensorFeatureEngineer(
                registry=registry,
                config=cross_sensor_config,
            )
            if self.config.include_zone_features
            else None
        )

        self.missingness_engine = MissingnessEngine()

    def _target_index(
        self,
        records: tuple[GoldenRecord, ...],
        *,
        source_origin: SourceOrigin,
        label_cutoff: datetime,
    ) -> dict[
        tuple[str, str, datetime],
        HistoricalPoint,
    ]:
        """Index eligible future target observations."""

        timeline = self.timeline_builder.build(
            records,
            forecast_origin=label_cutoff,
            source_origins=[source_origin],
        )

        index = {}

        for history in timeline.histories:
            for point in history.points:
                if point.is_missing or point.is_estimated or point.value is None:
                    continue

                if point.recovery_provenance == "BACKUP" and not point.c2_recovery_event_id:
                    continue

                if point.recovery_provenance not in {
                    "DIRECT",
                    "BACKUP",
                }:
                    continue

                key = (
                    point.zone_id,
                    point.sensor_instance_id,
                    point.observed_at,
                )

                index[key] = point

        return index

    def build(
        self,
        records: Iterable[GoldenRecord],
        *,
        start_time: datetime,
        end_time: datetime,
        label_cutoff: datetime,
        source_origin: SourceOrigin,
        schedules: Iterable[ReportingSchedule] = (),
        evidence_complete: bool = False,
    ) -> TrainingDataset:
        """Construct supervised historical training examples.

        Input features are reconstructed independently
        at every historical forecast origin.

        Future observations are used only as targets.
        """

        validate_timestamp(
            label_cutoff,
            "label_cutoff",
        )

        validate_timestamp(
            start_time,
            "start_time",
        )

        validate_timestamp(
            end_time,
            "end_time",
        )

        if end_time > label_cutoff:
            raise ValueError("Forecast origin range cannot extend beyond the label cutoff")

        source_origin = SourceOrigin(source_origin)

        origins = generate_forecast_origins(
            start_time=start_time,
            end_time=end_time,
            stride_seconds=(self.config.origin_stride_seconds),
            maximum_origins=(self.config.maximum_origins),
        )

        source_records = tuple(
            record
            for record in records
            if (record.source_origin == source_origin and record.is_available_as_of(label_cutoff))
        )

        schedules = tuple(schedules)

        target_index = self._target_index(
            source_records,
            source_origin=source_origin,
            label_cutoff=label_cutoff,
        )

        examples = []

        skipped = Counter()

        lookback = timedelta(seconds=self.config.lookback_seconds)

        for origin in origins:
            history_start = origin - lookback

            historical_records = (
                record
                for record in source_records
                if (
                    history_start <= record.observation.observed_at <= origin
                    and record.is_available_as_of(origin)
                )
            )

            timeline = self.timeline_builder.build(
                historical_records,
                forecast_origin=origin,
                source_origins=[source_origin],
            )

            feature_result = self.feature_engineer.transform(timeline)

            if feature_result.total_issues:
                skipped["feature_processing_issues"] += feature_result.total_issues

            if not feature_result.rows:
                skipped["origin_without_features"] += 1

                continue

            zone_index = {}

            if self.cross_sensor_engineer is not None:
                zone_result = self.cross_sensor_engineer.transform(feature_result.rows)

                zone_index = {row.zone_id: row for row in zone_result.rows}

                skipped["cross_sensor_issues"] += zone_result.total_issues

            for row in feature_result.rows:
                sensor = self.registry.get_sensor(
                    row.zone_id,
                    row.sensor_instance_id,
                )

                if (
                    sensor.backup_for_sensor_id is not None
                    and not self.config.include_backup_targets
                ):
                    skipped["backup_target_excluded"] += 1

                    continue

                history = timeline.get_sensor_history(
                    row.zone_id,
                    row.sensor_instance_id,
                    source_origin,
                )

                if history is None:
                    skipped["missing_sensor_history"] += 1

                    continue

                # Count normalized eligible observations,
                # not merely raw timeline measurements.

                eligible_count = 0

                for point in history.points:
                    if point.is_missing or point.is_estimated:
                        continue

                    try:
                        normalized = self.registry.normalize(
                            zone_id=point.zone_id,
                            sensor_instance_id=(point.sensor_instance_id),
                            device_id=point.device_id,
                            value=point.value,
                            unit=point.unit,
                        )

                    except (
                        InvalidMeasurementError,
                        UnknownSensorError,
                        UnsupportedUnitError,
                    ):
                        continue

                    if normalized is not None:
                        eligible_count += 1

                if eligible_count < self.config.minimum_eligible_history_points:
                    skipped["insufficient_history"] += 1

                    continue

                features = {f"sensor__{name}": value for name, value in row.features.items()}

                event_ids = set(row.input_event_ids)

                cross_sensor_version = None

                if self.config.include_zone_features:
                    zone_row = zone_index.get(row.zone_id)

                    if zone_row is not None:
                        features.update(
                            {f"context__{name}": value for name, value in zone_row.features.items()}
                        )

                        event_ids.update(zone_row.input_event_ids)

                        cross_sensor_version = zone_row.cross_sensor_version

                if self.config.include_missingness_features:
                    missingness = self.missingness_engine.evaluate(
                        history,
                        schedules,
                        start_time=history_start,
                        end_time=origin,
                        as_of=origin,
                        evidence_complete=(evidence_complete),
                    )

                    features.update(missingness.to_features())

                for horizon in self.config.candidate_horizons_seconds:
                    target_at = origin + timedelta(seconds=horizon)

                    if target_at > label_cutoff:
                        skipped["target_not_matured"] += 1

                        continue

                    target = target_index.get(
                        (
                            row.zone_id,
                            row.sensor_instance_id,
                            target_at,
                        )
                    )

                    if target is None:
                        skipped["missing_exact_target"] += 1

                        continue

                    if target.event_id in event_ids:
                        skipped["target_input_overlap"] += 1

                        continue

                    try:
                        target_value = self.registry.normalize(
                            zone_id=target.zone_id,
                            sensor_instance_id=(target.sensor_instance_id),
                            device_id=target.device_id,
                            value=target.value,
                            unit=target.unit,
                        )

                    except (
                        InvalidMeasurementError,
                        UnknownSensorError,
                        UnsupportedUnitError,
                    ):
                        skipped["invalid_target"] += 1

                        continue

                    if target_value is None or not math.isfinite(target_value):
                        skipped["invalid_target"] += 1

                        continue

                    example_features = dict(features)

                    example_features["horizon_seconds"] = horizon

                    # Invalid numerical features remain
                    # missing instead of becoming zero.

                    for name, value in example_features.items():
                        if value is not None and not math.isfinite(value):
                            example_features[name] = None

                    if len(examples) >= self.config.maximum_examples:
                        raise ValueError(
                            "Training example limit exceeded. Process smaller historical windows."
                        )

                    examples.append(
                        TrainingExample(
                            zone_id=row.zone_id,
                            sensor_instance_id=(row.sensor_instance_id),
                            family=row.family,
                            canonical_unit=(row.canonical_unit),
                            source_origin=source_origin,
                            forecast_origin=origin,
                            target_at=target_at,
                            target_available_at=(target.available_at),
                            target_stored_at=(target.stored_at),
                            horizon_seconds=horizon,
                            features=example_features,
                            target_value=target_value,
                            input_event_ids=tuple(sorted(event_ids)),
                            target_event_id=(target.event_id),
                            dataset_version=(self.config.dataset_version),
                            feature_version=(row.feature_version),
                            registry_version=(row.registry_version),
                            calibration_version=(row.calibration_version),
                            cross_sensor_version=(cross_sensor_version),
                        )
                    )

        examples.sort(
            key=lambda example: (
                example.forecast_origin,
                example.zone_id,
                example.sensor_instance_id,
                example.horizon_seconds,
            )
        )

        return TrainingDataset(
            dataset_version=(self.config.dataset_version),
            label_cutoff=label_cutoff,
            source_origin=source_origin,
            examples=tuple(examples),
            skipped_reasons={
                reason: count for reason, count in sorted(skipped.items()) if count > 0
            },
        )
