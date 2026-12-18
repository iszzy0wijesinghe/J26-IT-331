"""Multivariate environmental research features for GeoNex C3."""

import argparse
import json
import math
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from components.c3_forecasting.environmental_coverage import (
    load_environment_from_report,
    normalize_sensor_interval,
    normalize_timestamp,
)
from components.c3_forecasting.environmental_spatial_config import (
    HH_SITE_GROUP_ID,
    EnvironmentalSpatialConfig,
    configuration_sha256,
    load_spatial_config,
    resolve_spatial_configuration,
)
from components.c3_forecasting.feature_config import FeatureConfig
from components.c3_forecasting.historical_replay import ReplaySnapshot
from components.c3_forecasting.replay_features import (
    ReplayFeatureEngineer,
)
from components.c3_forecasting.sensor_registry import SensorRegistry
from shared.enums import SourceOrigin

ENVIRONMENTAL_FEATURE_VERSION = "environmental-features-1.0.0"

DEFAULT_MAXIMUM_AGE_INTERVALS = 2.0

BASE_FEATURE_KEYS = (
    "latest_value",
    "latest_value_age_seconds",
    "previous_value",
    "value_change",
    "eligible_time_gap_seconds",
    "change_per_hour",
    "has_eligible_value",
    "latest_evidence_missing",
)

CURRENT_VALUE_FEATURES = frozenset(
    {
        "latest_value",
        "previous_value",
        "value_change",
        "change_per_hour",
        "eligible_time_gap_seconds",
    }
)

QUALITY_FEATURE_KEYS = (
    "observed_evidence_count",
    "eligible_evidence_count",
    "degraded_evidence_count",
    "degraded_evidence_fraction",
)

ROLLING_FEATURE_SUFFIXES = (
    "observed_count",
    "eligible_count",
    "degraded_count",
    "degraded_fraction",
    "observed_span_seconds",
    "mean",
    "std",
    "min",
    "max",
    "range",
    "change",
)

NumericFeature = int | float | None


def sensor_feature_prefix(
    zone_id: str,
    sensor_instance_id: str,
) -> str:
    """Create collision-resistant readable feature namespaces."""

    zone = quote(
        zone_id,
        safe="",
    )

    sensor = quote(
        sensor_instance_id,
        safe="",
    )

    return f"sensor::{zone}::{sensor}::"


def validate_maximum_age_intervals(
    value: float,
) -> float:

    if isinstance(value, bool):
        raise ValueError("Maximum age intervals must be numeric")

    if not isinstance(value, (int, float)):
        raise ValueError("Maximum age intervals must be numeric")

    if not math.isfinite(value) or value <= 0:
        raise ValueError("Maximum age intervals must be positive and finite")

    return float(value)


def validate_numeric_feature(
    value,
) -> NumericFeature:

    if value is None:
        return None

    if isinstance(value, bool):
        raise ValueError("Boolean environmental feature is not supported")

    if not isinstance(value, (int, float)):
        raise ValueError("Environmental feature must be numeric or null")

    if not math.isfinite(value):
        raise ValueError("Non-finite environmental feature")

    return value


def selected_feature_keys(
    config: FeatureConfig,
) -> tuple[str, ...]:
    """Define consistent columns independent of missing sensors."""

    keys = list(BASE_FEATURE_KEYS)

    if config.include_quality_features:
        keys.extend(QUALITY_FEATURE_KEYS)

    if config.include_rolling_features:
        for window in config.rolling_windows_seconds:
            prefix = f"w{window}s"

            keys.extend(f"{prefix}_{suffix}" for suffix in ROLLING_FEATURE_SUFFIXES)

            if config.include_trend_features:
                keys.append(f"{prefix}_trend_per_hour")

    # Rainfall accumulation is intentionally excluded until
    # its original measurement semantics are verified.

    return tuple(keys)


def missing_sensor_features(
    feature_keys: tuple[str, ...],
) -> dict[str, NumericFeature]:

    features = {key: None for key in feature_keys}

    for key in feature_keys:
        if key.endswith("_count"):
            features[key] = 0

    features["has_eligible_value"] = 0

    features["latest_evidence_missing"] = 1

    return features


class EnvironmentalFeatureBuilder:
    """Build multivariate features from retrospective snapshots."""

    def __init__(
        self,
        registry: SensorRegistry,
        spatial_config: EnvironmentalSpatialConfig,
        *,
        feature_config: FeatureConfig | None = None,
        maximum_age_intervals: float = (DEFAULT_MAXIMUM_AGE_INTERVALS),
    ) -> None:

        self.registry = registry

        self.spatial_config = spatial_config

        self.maximum_age_intervals = validate_maximum_age_intervals(maximum_age_intervals)

        self.resolution = resolve_spatial_configuration(
            spatial_config,
            registry,
        )

        self.engineer = ReplayFeatureEngineer(
            registry,
            config=feature_config,
        )

        self.feature_keys = selected_feature_keys(self.engineer.config)

        self.spatial_config_sha256 = configuration_sha256(spatial_config)

    def get_group(
        self,
        group_id: str,
    ):

        for group in self.spatial_config.groups:
            if group.group_id == group_id:
                return group

        raise ValueError(f"Unknown environmental group: {group_id}")

    def transform(
        self,
        snapshot: ReplaySnapshot,
        *,
        group_id: str,
    ) -> dict:
        """Generate one consistent environmental feature row."""

        if snapshot.source_origin != SourceOrigin.EXTERNAL:
            raise ValueError("External retrospective snapshot required")

        if snapshot.assessment_context != "RETROSPECTIVE":
            raise ValueError("Retrospective environmental snapshot required")

        origin = normalize_timestamp(snapshot.forecast_origin)

        group = self.get_group(group_id)

        member_keys = {member.sensor_key for member in group.members}

        relevant_histories = tuple(
            history
            for history in snapshot.histories
            if (
                history.zone_id,
                history.sensor_instance_id,
            )
            in member_keys
        )

        history_keys = [
            (
                history.zone_id,
                history.sensor_instance_id,
            )
            for history in relevant_histories
        ]

        if len(set(history_keys)) != len(history_keys):
            raise ValueError("Duplicate histories in environmental snapshot")

        selected_snapshot = replace(
            snapshot,
            histories=relevant_histories,
        )

        rows = self.engineer.transform(selected_snapshot)

        row_index = {}

        for row in rows:
            key = (
                row.zone_id,
                row.sensor_instance_id,
            )

            if key in row_index:
                raise ValueError("Duplicate environmental feature rows")

            if key not in member_keys:
                raise ValueError("Unexpected environmental feature row")

            if row.forecast_origin != origin:
                raise ValueError("Feature forecast origin mismatch")

            if row.registry_version != self.registry.version:
                raise ValueError("Feature registry version mismatch")

            row_index[key] = row

        features: dict[str, NumericFeature] = {}

        sensor_details = []

        all_event_ids: set[str] = set()

        family_totals: dict[str, int] = {}

        family_usable: dict[str, int] = {}

        usable_count = 0

        stale_count = 0

        missing_count = 0

        degraded_count = 0

        for member in sorted(
            group.members,
            key=lambda item: item.sensor_key,
        ):
            sensor = self.registry.get_sensor(
                member.zone_id,
                member.sensor_instance_id,
            )

            family = self.registry.get_family(sensor.family)

            interval_seconds = normalize_sensor_interval(sensor.interval_seconds)

            maximum_age_seconds = interval_seconds * self.maximum_age_intervals

            prefix = sensor_feature_prefix(
                member.zone_id,
                member.sensor_instance_id,
            )

            row = row_index.get(member.sensor_key)

            family_totals[sensor.family] = (
                family_totals.get(
                    sensor.family,
                    0,
                )
                + 1
            )

            family_usable.setdefault(
                sensor.family,
                0,
            )

            if row is None:
                values = missing_sensor_features(self.feature_keys)

                input_event_ids = ()

                status = "NO_ELIGIBLE_VALUE"

            else:
                if (
                    row.family != sensor.family
                    or row.canonical_unit != family.canonical_unit
                    or row.calibration_version != sensor.calibration_version
                ):
                    raise ValueError("Environmental feature metadata mismatch")

                values = {
                    key: validate_numeric_feature(row.features.get(key))
                    for key in self.feature_keys
                }

                input_event_ids = tuple(row.input_event_ids)

                age = values["latest_value_age_seconds"]

                latest = values["latest_value"]

                if age is not None and age < 0:
                    raise ValueError("Negative environmental evidence age")

                if latest is None:
                    status = "NO_ELIGIBLE_VALUE"

                elif age is None:
                    status = "NO_ELIGIBLE_VALUE"

                elif age > maximum_age_seconds:
                    status = "STALE"

                elif values["latest_evidence_missing"] != 0:
                    status = "LATEST_EVIDENCE_UNAVAILABLE"

                else:
                    status = "USABLE"

            current_usable = status == "USABLE"

            if current_usable:
                usable_count += 1

                family_usable[sensor.family] += 1

            else:
                # Retain historical window statistics, but
                # don't present stale or degraded values
                # as current sensor measurements.

                for key in CURRENT_VALUE_FEATURES:
                    values[key] = None

            if status == "STALE":
                stale_count += 1

            elif status == "NO_ELIGIBLE_VALUE":
                missing_count += 1

            elif status == "LATEST_EVIDENCE_UNAVAILABLE":
                degraded_count += 1

            for key in self.feature_keys:
                features[prefix + key] = values[key]

            features[prefix + "current_usable"] = int(current_usable)

            features[prefix + "current_stale"] = int(status == "STALE")

            features[prefix + "current_unavailable"] = int(not current_usable)

            features[prefix + "maximum_age_seconds"] = maximum_age_seconds

            all_event_ids.update(input_event_ids)

            sensor_details.append(
                {
                    "zone_id": member.zone_id,
                    "sensor_instance_id": (member.sensor_instance_id),
                    "family": sensor.family,
                    "canonical_unit": family.canonical_unit,
                    "role": member.role,
                    "relationship_status": (member.relationship_status),
                    "nominal_interval_seconds": (interval_seconds),
                    "maximum_age_seconds": maximum_age_seconds,
                    "status": status,
                    "latest_value": values["latest_value"],
                    "latest_value_age_seconds": values["latest_value_age_seconds"],
                    "input_event_count": len(input_event_ids),
                    "input_event_ids": list(input_event_ids),
                }
            )

        sensor_count = len(group.members)

        usable_family_count = sum(count > 0 for count in family_usable.values())

        for family_name in sorted(family_totals):
            family_prefix = f"family::{quote(family_name, safe='')}::"

            features[family_prefix + "registered_count"] = family_totals[family_name]

            features[family_prefix + "usable_count"] = family_usable[family_name]

            features[family_prefix + "usable_fraction"] = (
                family_usable[family_name] / family_totals[family_name]
            )

        features["group::sensor_count"] = sensor_count

        features["group::usable_sensor_count"] = usable_count

        features["group::usable_sensor_fraction"] = usable_count / sensor_count

        features["group::usable_family_count"] = usable_family_count

        features["group::stale_sensor_count"] = stale_count

        features["group::missing_sensor_count"] = missing_count

        features["group::degraded_sensor_count"] = degraded_count

        features["group::all_sensors_usable"] = int(usable_count == sensor_count)

        return {
            "environmental_feature_version": (ENVIRONMENTAL_FEATURE_VERSION),
            "group_id": group.group_id,
            "scope": group.scope,
            "site_id": group.site_id,
            "target_zone_id": group.target_zone_id,
            "forecast_origin": origin.isoformat(),
            "history_start": (snapshot.history_start.isoformat()),
            "source_origin": "EXTERNAL",
            "assessment_context": "RETROSPECTIVE",
            "data_purpose": "RESEARCH",
            "registry_version": self.registry.version,
            "registry_sha256": (self.engineer.registry_sha256),
            "spatial_config_sha256": (self.spatial_config_sha256),
            "feature_config_sha256": (self.engineer.feature_config_sha256),
            "replay_policy_sha256": (snapshot.replay_policy_sha256),
            "maximum_age_intervals": (self.maximum_age_intervals),
            "sensor_count": sensor_count,
            "usable_sensor_count": usable_count,
            "stale_sensor_count": stale_count,
            "missing_sensor_count": missing_count,
            "degraded_sensor_count": degraded_count,
            "family_count": len(family_totals),
            "usable_family_count": usable_family_count,
            "feature_count": len(features),
            "feature_schema": sorted(features),
            "features": features,
            "sensor_details": sensor_details,
            "input_event_ids": sorted(all_event_ids),
            "input_event_count": len(all_event_ids),
            "source_metadata_verified": False,
            "spatial_mapping_verified": False,
            "rainfall_aggregation_authorized": False,
            "future_target_used": False,
            "model_training_authorized": False,
            "zone_risk_prediction_authorized": False,
            "production_approval": False,
        }


def main() -> None:

    parser = argparse.ArgumentParser(
        description=("Generate multivariate retrospective environmental research features")
    )

    parser.add_argument(
        "--ingestion-report",
        required=True,
    )

    parser.add_argument(
        "--spatial-config",
        required=True,
    )

    parser.add_argument(
        "--moisture",
        required=True,
    )

    parser.add_argument(
        "--rainfall",
        required=True,
    )

    parser.add_argument(
        "--tilt",
        required=True,
    )

    parser.add_argument(
        "--group",
        default=HH_SITE_GROUP_ID,
    )

    parser.add_argument(
        "--origin",
        required=True,
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--maximum-age-intervals",
        type=float,
        default=DEFAULT_MAXIMUM_AGE_INTERVALS,
    )

    parser.add_argument(
        "--output",
        default=("experiments/c3/research_runs/hh_environment_feature_row.json"),
    )

    args = parser.parse_args()

    environment = load_environment_from_report(
        report_path=args.ingestion_report,
        moisture_path=args.moisture,
        rainfall_path=args.rainfall,
        tilt_path=args.tilt,
    )

    spatial_config = load_spatial_config(args.spatial_config)

    builder = EnvironmentalFeatureBuilder(
        environment.registry,
        spatial_config,
        maximum_age_intervals=args.maximum_age_intervals,
    )

    group = builder.get_group(args.group)

    zone_ids = sorted({member.zone_id for member in group.members})

    snapshot = environment.replay.snapshot(
        args.origin,
        zone_ids=zone_ids,
    )

    result = builder.transform(
        snapshot,
        group_id=args.group,
    )

    result["source_file_sha256"] = environment.metadata["source_file_sha256"]

    result["source_assumptions"] = environment.assumptions.summary()

    output_path = Path(args.output)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path.write_text(
        json.dumps(
            result,
            indent=4,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )

    summary = {
        key: value
        for key, value in result.items()
        if key
        not in {
            "features",
            "feature_schema",
            "input_event_ids",
            "sensor_details",
        }
    }

    summary["sensor_details"] = [
        {key: value for key, value in sensor.items() if key != "input_event_ids"}
        for sensor in result["sensor_details"]
    ]

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Environmental feature row:",
        output_path,
    )


if __name__ == "__main__":
    main()
