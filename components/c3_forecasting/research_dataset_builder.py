"""Build retrospective multi-horizon C3 research datasets."""

import math
from collections import Counter
from datetime import timedelta

from components.c3_forecasting.cross_sensor_config import (
    CrossSensorConfig,
)
from components.c3_forecasting.cross_sensor_features import (
    CrossSensorFeatureEngineer,
)
from components.c3_forecasting.feature_config import (
    FeatureConfig,
)
from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.replay_features import (
    ReplayFeatureEngineer,
)
from components.c3_forecasting.research_dataset import (
    ResearchTrainingDataset,
    ResearchTrainingExample,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)
from components.c3_forecasting.target_alignment import (
    TargetAlignmentEngine,
)


class ResearchDatasetBuilder:
    """Generate source-aware retrospective training examples."""

    def __init__(
        self,
        replay: HistoricalReplayEngine,
        registry: SensorRegistry,
        feature_config: FeatureConfig | None = None,
        cross_sensor_config: CrossSensorConfig | None = None,
        *,
        include_zone_features: bool = True,
        include_backup_targets: bool = False,
        maximum_examples: int = 100_000,
    ) -> None:

        if maximum_examples <= 0:
            raise ValueError("Maximum example count must be positive")

        self.replay = replay

        self.registry = registry

        self.maximum_examples = maximum_examples

        self.include_backup_targets = include_backup_targets

        self.feature_engineer = ReplayFeatureEngineer(
            registry=registry,
            config=feature_config,
        )

        if self.feature_engineer.registry_sha256 != replay.registry_sha256:
            raise ValueError("Research registry snapshot mismatch")

        self.cross_sensor_engineer = (
            CrossSensorFeatureEngineer(
                registry=registry,
                config=cross_sensor_config,
            )
            if include_zone_features
            else None
        )

        self.aligner = TargetAlignmentEngine(replay)

    def build(
        self,
        *,
        start_time,
        end_time,
        label_cutoff,
        zone_ids=None,
    ) -> ResearchTrainingDataset:
        """Build retrospective supervised examples."""

        validate_timestamp(
            start_time,
            "start_time",
        )

        validate_timestamp(
            end_time,
            "end_time",
        )

        validate_timestamp(
            label_cutoff,
            "label_cutoff",
        )

        if end_time > label_cutoff:
            raise ValueError("Origin range exceeds label cutoff")

        zones = None if zone_ids is None else tuple(zone_ids)

        origins = self.replay.generate_origins(
            start_time=start_time,
            end_time=end_time,
        )

        config = self.replay.config

        examples = []

        skipped = Counter()

        delay = timedelta(seconds=(config.assumed_availability_delay_seconds))

        tolerance = timedelta(seconds=config.target_tolerance_seconds)

        for origin in origins:
            snapshot = self.replay.snapshot(
                origin,
                zone_ids=zones,
            )

            rows = self.feature_engineer.transform(snapshot)

            if not rows:
                skipped["origin_without_features"] += 1

                continue

            zone_index = {}

            if self.cross_sensor_engineer is not None:
                context = self.cross_sensor_engineer.transform(rows)

                zone_index = {row.zone_id: row for row in context.rows}

                skipped["cross_sensor_issues"] += context.total_issues

            for row in rows:
                sensor = self.registry.get_sensor(
                    row.zone_id,
                    row.sensor_instance_id,
                )

                family = self.registry.get_family(row.family)

                if sensor.backup_for_sensor_id is not None and not self.include_backup_targets:
                    skipped["backup_target_excluded"] += 1

                    continue

                if family.measurement_kind not in {
                    "instantaneous",
                    "rate",
                }:
                    skipped["unsupported_measurement_kind"] += 1

                    continue

                history = snapshot.get_history(
                    row.zone_id,
                    row.sensor_instance_id,
                )

                if (
                    history is None
                    or history.eligible_count < config.minimum_eligible_history_points
                ):
                    skipped["insufficient_history"] += 1

                    continue

                features = {f"sensor__{name}": value for name, value in row.features.items()}

                event_ids = set(row.input_event_ids)

                cross_sensor_version = None

                zone_row = zone_index.get(row.zone_id)

                if zone_row is not None:
                    features.update(
                        {f"context__{name}": value for name, value in zone_row.features.items()}
                    )

                    event_ids.update(zone_row.input_event_ids)

                    cross_sensor_version = zone_row.cross_sensor_version

                for horizon in config.candidate_horizons_seconds:
                    target = self.aligner.align(
                        zone_id=row.zone_id,
                        sensor_instance_id=(row.sensor_instance_id),
                        forecast_origin=origin,
                        horizon_seconds=horizon,
                        label_cutoff=label_cutoff,
                    )

                    if not target.is_matched:
                        skipped[target.status.value.lower()] += 1

                        continue

                    point = target.point

                    if point is None:
                        raise RuntimeError("Matched target has no evidence")

                    observation = point.observation

                    if observation.observation_id in event_ids:
                        raise ValueError("Research target leaked into inputs")

                    target_value = target.target_value

                    if target_value is None or not math.isfinite(target_value):
                        raise ValueError("Invalid matched target")

                    if family.minimum is not None and target_value < family.minimum:
                        raise ValueError("Target below physical bounds")

                    if family.maximum is not None and target_value > family.maximum:
                        raise ValueError("Target above physical bounds")

                    requested_at = target.requested_target_at

                    search_mature_at = requested_at + tolerance + delay

                    example_features = dict(features)

                    example_features["horizon_seconds"] = horizon

                    if len(examples) >= self.maximum_examples:
                        raise ValueError("Research example limit exceeded")

                    examples.append(
                        ResearchTrainingExample(
                            zone_id=row.zone_id,
                            sensor_instance_id=(row.sensor_instance_id),
                            family=row.family,
                            canonical_unit=(row.canonical_unit),
                            forecast_origin=origin,
                            history_start=(snapshot.history_start),
                            requested_target_at=(requested_at),
                            actual_target_at=(point.observed_at),
                            requested_horizon_seconds=(horizon),
                            actual_horizon_seconds=(target.actual_horizon_seconds),
                            alignment_error_seconds=(target.alignment_error_seconds),
                            target_search_mature_at=(search_mature_at),
                            target_assumed_available_at=(point.assumed_available_at),
                            target_imported_at=(observation.imported_at),
                            target_value=target_value,
                            features=example_features,
                            input_observation_ids=tuple(sorted(event_ids)),
                            target_observation_id=(observation.observation_id),
                            target_dataset_id=(observation.dataset_id),
                            target_source_file_sha256=(observation.source_file_sha256),
                            feature_version=(row.feature_version),
                            registry_version=(row.registry_version),
                            calibration_version=(row.calibration_version),
                            cross_sensor_version=(cross_sensor_version),
                            replay_policy_sha256=(self.replay.policy_sha256),
                            feature_config_sha256=(self.feature_engineer.feature_config_sha256),
                            registry_sha256=(self.replay.registry_sha256),
                        )
                    )

        examples.sort(
            key=lambda example: (
                example.forecast_origin,
                example.zone_id,
                example.sensor_instance_id,
                example.requested_horizon_seconds,
            )
        )

        return ResearchTrainingDataset(
            label_cutoff=label_cutoff,
            examples=tuple(examples),
            dataset_ids=self.replay.dataset_ids,
            source_file_hashes=(self.replay.source_file_hashes),
            replay_policy_sha256=(self.replay.policy_sha256),
            feature_config_sha256=(self.feature_engineer.feature_config_sha256),
            registry_sha256=(self.replay.registry_sha256),
            skipped_reasons={
                reason: count for reason, count in sorted(skipped.items()) if count > 0
            },
        )
