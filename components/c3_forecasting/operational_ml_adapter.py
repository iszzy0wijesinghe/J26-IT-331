"""Adapt verified operational datasets for C3 model development."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    EnvironmentalPartition,
)
from components.c3_forecasting.environmental_ml_training import (
    verify_training_pair,
)
from components.c3_forecasting.operational_dataset_splitter import (
    OperationalSplitConfig,
    build_operational_dataset_split,
)
from components.c3_forecasting.operational_model_compatibility import (
    ModelFeatureReference,
)

ADAPTER_VERSION = "operational-ml-adapter-1.0.0"

CONFIGURATION_HASH_FIELDS = (
    "registry_sha256",
    "readiness_policy_sha256",
    "feature_config_sha256",
    "cross_sensor_config_sha256",
)


@dataclass(frozen=True, slots=True)
class OperationalMLGroup:
    """Model development inputs for one operational target."""

    source_origin: str

    group: EnvironmentalGroup

    calibration_version: str

    dataset_sha256: str

    split_sha256: str

    configuration_hashes: dict[str, str]

    feature_references: tuple[ModelFeatureReference, ...]

    training: EnvironmentalPartition

    validation: EnvironmentalPartition

    planned_training_examples: int

    planned_validation_examples: int

    planned_test_examples: int

    def summary(self) -> dict:
        """Summarize inputs without exposing actual target values."""

        return {
            "source_origin": self.source_origin,
            "zone_id": self.group.zone_id,
            "sensor_instance_id": self.group.sensor_instance_id,
            "family": self.group.family,
            "canonical_unit": self.group.canonical_unit,
            "calibration_version": self.calibration_version,
            "horizon_seconds": self.group.horizon_seconds,
            "feature_count": len(self.feature_references),
            "sensor_feature_count": sum(
                reference.scope == "SENSOR" for reference in self.feature_references
            ),
            "zone_feature_count": sum(
                reference.scope == "ZONE" for reference in self.feature_references
            ),
            "planned_training_examples": (self.planned_training_examples),
            "planned_validation_examples": (self.planned_validation_examples),
            "planned_test_examples": self.planned_test_examples,
            "training_examples": self.training.sample_count,
            "validation_examples": self.validation.sample_count,
            "training_coverage": (
                self.training.sample_count / self.planned_training_examples
                if self.planned_training_examples
                else 0.0
            ),
            "validation_coverage": (
                self.validation.sample_count / self.planned_validation_examples
                if self.planned_validation_examples
                else 0.0
            ),
            "independent_test_loaded": False,
        }


@dataclass(frozen=True, slots=True)
class OperationalMLInputs:
    """Prepared operational model-development inputs."""

    source_origin: str

    dataset_sha256: str

    split_sha256: str

    groups: tuple[OperationalMLGroup, ...]

    rejected_groups: tuple[dict, ...]

    def summary(self) -> dict:
        """Return a report suitable for diagnostics."""

        return {
            "adapter_version": ADAPTER_VERSION,
            "status": ("ML_INPUTS_PREPARED" if self.groups else "NO_ELIGIBLE_SPLIT_GROUPS"),
            "source_origin": self.source_origin,
            "dataset_sha256": self.dataset_sha256,
            "split_sha256": self.split_sha256,
            "prepared_group_count": len(self.groups),
            "rejected_group_count": len(self.rejected_groups),
            "total_training_examples": sum(group.training.sample_count for group in self.groups),
            "total_validation_examples": sum(
                group.validation.sample_count for group in self.groups
            ),
            "supported_training_horizons_seconds": sorted(
                {group.group.horizon_seconds for group in self.groups}
            ),
            "groups": [group.summary() for group in self.groups],
            "rejected_groups": list(self.rejected_groups),
            "independent_test_loaded": False,
            "models_trained": False,
            "model_training_authorized": False,
            "predictions_generated": False,
            "production_approval": False,
        }


def parse_timestamp(value: str) -> datetime:
    """Parse a timezone-aware operational timestamp."""

    timestamp = datetime.fromisoformat(value)

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")

    return timestamp.astimezone(UTC)


def numeric_value(value: object) -> float:
    """Convert valid numeric evidence into a model input."""

    if value is None:
        return float("nan")

    if isinstance(value, bool):
        raise ValueError("Boolean feature value is invalid")

    if not isinstance(value, (int, float)):
        raise ValueError("Non-numeric feature value")

    result = float(value)

    if not math.isfinite(result):
        raise ValueError("Non-finite feature value")

    return result


def required_numeric(value: object) -> float:
    """Require a finite observation or persistence target."""

    result = numeric_value(value)

    if not math.isfinite(result):
        raise ValueError("Required numeric value is missing")

    return result


def group_key(record: dict) -> tuple[str, str, str, int]:
    """Return the complete operational group identity."""

    return (
        record["source_origin"],
        record["zone_id"],
        record["sensor_instance_id"],
        record["horizon_seconds"],
    )


def configuration_hashes(snapshot: dict) -> dict[str, str]:
    """Extract the model-relevant operational configuration."""

    result = {}

    for name in CONFIGURATION_HASH_FIELDS:
        value = snapshot.get(name)

        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)
        ):
            raise ValueError(f"Invalid configuration checksum: {name}")

        result[name] = value

    return result


def find_sensor_row(
    snapshot: dict,
    example: dict,
) -> dict:
    """Locate the target sensor's historical feature row."""

    matches = [
        row
        for row in snapshot["feature_rows"]
        if (
            row["sensor_instance_id"] == example["sensor_instance_id"]
            and row["zone_id"] == example["zone_id"]
        )
    ]

    if len(matches) != 1:
        raise ValueError("Expected exactly one target sensor feature row")

    row = matches[0]

    for name in (
        "source_origin",
        "zone_id",
        "sensor_instance_id",
        "family",
        "canonical_unit",
        "calibration_version",
    ):
        if row.get(name) != example.get(name):
            raise ValueError(f"Target sensor identity mismatch: {name}")

    if parse_timestamp(row["forecast_origin"]) != parse_timestamp(example["forecast_origin"]):
        raise ValueError("Sensor feature origin mismatch")

    return row


def find_zone_row(
    snapshot: dict,
    example: dict,
) -> dict | None:
    """Locate a same-zone cross-sensor feature row."""

    matches = [
        row for row in snapshot.get("zone_feature_rows", []) if row["zone_id"] == example["zone_id"]
    ]

    if len(matches) > 1:
        raise ValueError("Duplicate zone feature rows")

    if not matches:
        return None

    row = matches[0]

    if row["source_origin"] != example["source_origin"]:
        raise ValueError("Zone feature source mismatch")

    if parse_timestamp(row["forecast_origin"]) != parse_timestamp(example["forecast_origin"]):
        raise ValueError("Zone feature origin mismatch")

    return row


def snapshot_for_example(
    snapshots: dict[str, dict],
    example: dict,
) -> dict:
    """Resolve a historical snapshot for an example."""

    snapshot = snapshots.get(example["feature_snapshot_sha256"])

    if snapshot is None:
        raise ValueError("Feature snapshot not found")

    if snapshot["source_origin"] != example["source_origin"]:
        raise ValueError("Snapshot source mismatch")

    if parse_timestamp(snapshot["forecast_origin"]) != parse_timestamp(example["forecast_origin"]):
        raise ValueError("Snapshot forecast origin mismatch")

    return snapshot


def build_feature_references(
    row: dict,
    *,
    scope: str,
    sensor_instance_id: str | None,
) -> tuple[ModelFeatureReference, ...]:
    """Freeze a deterministic feature schema from training."""

    features = row["features"]

    if not isinstance(features, dict):
        raise ValueError("Invalid feature dictionary")

    if not features:
        raise ValueError("Empty feature dictionary")

    if any(not isinstance(name, str) or not name for name in features):
        raise ValueError("Invalid feature name")

    return tuple(
        ModelFeatureReference(
            scope=scope,
            sensor_instance_id=sensor_instance_id,
            feature_name=name,
            feature_schema_sha256=(row["feature_schema_sha256"]),
            allow_missing=True,
        )
        for name in sorted(features)
    )


def reference_name(
    reference: ModelFeatureReference,
) -> str:
    """Build a unique model input column name."""

    if reference.scope == "SENSOR":
        return f"sensor::{reference.sensor_instance_id}::{reference.feature_name}"

    return f"zone::{reference.feature_name}"


def make_partition(
    *,
    group: EnvironmentalGroup,
    examples: list[dict],
    snapshots: dict[str, dict],
    references: tuple[ModelFeatureReference, ...],
    expected_configuration: dict[str, str],
    partition: str,
    allow_independent_test: bool = False,
) -> EnvironmentalPartition:
    """Build a chronological operational model partition."""

    allowed_partitions = {
        "TRAINING",
        "VALIDATION",
    }

    if allow_independent_test:
        allowed_partitions.add("TEST")

    if partition not in allowed_partitions:
        raise ValueError("Requested model partition is not authorized")

    feature_names = tuple(reference_name(reference) for reference in references)

    if len(feature_names) != len(set(feature_names)):
        raise ValueError("Duplicate model feature names")

    ordered = sorted(
        examples,
        key=lambda example: parse_timestamp(example["forecast_origin"]),
    )

    matrix = []

    targets = []

    persistence = []

    row_ids = []

    forecast_origins = []

    target_timestamps = []

    actual_available_timestamps = []

    actual_observation_ids = []

    for example in ordered:
        snapshot = snapshot_for_example(
            snapshots,
            example,
        )

        if configuration_hashes(snapshot) != expected_configuration:
            raise ValueError("Operational configuration changed")

        sensor_row = find_sensor_row(
            snapshot,
            example,
        )

        zone_row = find_zone_row(
            snapshot,
            example,
        )

        values = []

        for reference in references:
            row = sensor_row if reference.scope == "SENSOR" else zone_row

            if row is None:
                raise ValueError("Required feature scope unavailable")

            if row["feature_schema_sha256"] != reference.feature_schema_sha256:
                raise ValueError("Feature schema changed")

            if reference.feature_name not in row["features"]:
                raise ValueError("Required feature name unavailable")

            value = numeric_value(row["features"][reference.feature_name])

            if not reference.allow_missing and not math.isfinite(value):
                raise ValueError("Required model feature is missing")

            values.append(value)

        if not example["example_available"]:
            raise ValueError("Unavailable example selected")

        if not example["actual_eligible"]:
            raise ValueError("Ineligible actual target")

        if example["actual_is_estimated"]:
            raise ValueError("Estimated actual target")

        matrix.append(values)

        targets.append(required_numeric(example["actual_value"]))

        persistence.append(required_numeric(example["baseline_value"]))

        row_ids.append(example["example_id"])

        forecast_origins.append(parse_timestamp(example["forecast_origin"]))

        target_timestamps.append(parse_timestamp(example["target_at"]))

        actual_available_timestamps.append(parse_timestamp(example["actual_available_at"]))

        actual_id = example["actual_observation_id"]

        if not isinstance(actual_id, str) or not actual_id:
            raise ValueError("Missing actual observation identity")

        actual_observation_ids.append(actual_id)

    if len(set(forecast_origins)) != len(forecast_origins):
        raise ValueError("Duplicate forecast origins")

    if len(set(actual_observation_ids)) != len(actual_observation_ids):
        raise ValueError("Duplicate actual observations")

    X = np.asarray(
        matrix,
        dtype=np.float64,
    ).reshape(
        len(ordered),
        len(references),
    )

    y = np.asarray(
        targets,
        dtype=np.float64,
    )

    baseline = np.asarray(
        persistence,
        dtype=np.float64,
    )

    return EnvironmentalPartition(
        group=group,
        partition=partition,
        feature_names=feature_names,
        X=X,
        y=y,
        persistence_predictions=baseline,
        row_ids=tuple(row_ids),
        forecast_origins=tuple(forecast_origins),
        target_timestamps=tuple(target_timestamps),
        actual_available_timestamps=tuple(actual_available_timestamps),
        actual_observation_ids=tuple(actual_observation_ids),
    )


def prepare_group(
    *,
    summary: dict,
    training_examples: list[dict],
    validation_examples: list[dict],
    snapshots: dict[str, dict],
    dataset_sha256: str,
    split_sha256: str,
) -> OperationalMLGroup:
    """Prepare one isolated sensor and horizon group."""

    if not training_examples or not validation_examples:
        raise ValueError("Training and validation examples are required")

    group = EnvironmentalGroup(
        sensor_instance_id=summary["sensor_instance_id"],
        zone_id=summary["zone_id"],
        family=summary["family"],
        canonical_unit=summary["canonical_unit"],
        horizon_seconds=summary["horizon_seconds"],
    )

    first = min(
        training_examples,
        key=lambda example: parse_timestamp(example["forecast_origin"]),
    )

    snapshot = snapshot_for_example(
        snapshots,
        first,
    )

    expected_configuration = configuration_hashes(snapshot)

    sensor_row = find_sensor_row(
        snapshot,
        first,
    )

    references = build_feature_references(
        sensor_row,
        scope="SENSOR",
        sensor_instance_id=group.sensor_instance_id,
    )

    # Include zone features only when their scope is
    # consistently available in the training partition.

    training_zone_rows = [
        find_zone_row(
            snapshot_for_example(snapshots, example),
            example,
        )
        for example in training_examples
    ]

    if all(row is not None for row in training_zone_rows):
        first_zone_row = find_zone_row(
            snapshot,
            first,
        )

        if first_zone_row is not None:
            references += build_feature_references(
                first_zone_row,
                scope="ZONE",
                sensor_instance_id=None,
            )

    for example in training_examples + validation_examples:
        if group_key(example) != group_key(summary):
            raise ValueError("Operational group mismatch")

        for name in (
            "family",
            "canonical_unit",
            "calibration_version",
        ):
            if example[name] != summary[name]:
                raise ValueError(f"Group metadata changed: {name}")

    training = make_partition(
        group=group,
        examples=training_examples,
        snapshots=snapshots,
        references=references,
        expected_configuration=expected_configuration,
        partition="TRAINING",
    )

    validation = make_partition(
        group=group,
        examples=validation_examples,
        snapshots=snapshots,
        references=references,
        expected_configuration=expected_configuration,
        partition="VALIDATION",
    )

    verify_training_pair(
        training,
        validation,
    )

    if not np.isfinite(training.X).any():
        raise ValueError("No usable training features")

    return OperationalMLGroup(
        source_origin=summary["source_origin"],
        group=group,
        calibration_version=summary["calibration_version"],
        dataset_sha256=dataset_sha256,
        split_sha256=split_sha256,
        configuration_hashes=expected_configuration,
        feature_references=references,
        training=training,
        validation=validation,
        planned_training_examples=(summary["planned_training_examples"]),
        planned_validation_examples=(summary["planned_validation_examples"]),
        planned_test_examples=(summary["planned_test_examples"]),
    )


def build_operational_ml_inputs(
    *,
    dataset: dict,
    split: dict,
) -> OperationalMLInputs:
    """Verify dataset and prepare model-development groups."""

    # Rebuild the split to detect modified assignments,
    # inconsistent metadata or invalid dataset identity.

    config = OperationalSplitConfig.model_validate(split["configuration"])

    verified_split = build_operational_dataset_split(
        dataset=dataset,
        config=config,
    )

    if verified_split != split:
        raise ValueError("Operational split integrity verification failed")

    snapshots = {snapshot["snapshot_sha256"]: snapshot for snapshot in dataset["feature_snapshots"]}

    examples = {example["example_id"]: example for example in dataset["examples"]}

    selected: dict[
        tuple[str, str, str, int],
        dict[str, list[dict]],
    ] = {}

    for assignment in verified_split["assignments"]:
        partition = assignment["partition"]

        # Independent test examples are never returned
        # to the candidate training engine.

        if partition not in ("TRAINING", "VALIDATION"):
            continue

        key = group_key(assignment)

        partitions = selected.setdefault(
            key,
            {
                "TRAINING": [],
                "VALIDATION": [],
            },
        )

        partitions[partition].append(examples[assignment["example_id"]])

    prepared = []
    rejected = []

    for summary in verified_split["groups"]:
        key = group_key(summary)

        identity = {
            "source_origin": summary["source_origin"],
            "zone_id": summary["zone_id"],
            "sensor_instance_id": (summary["sensor_instance_id"]),
            "horizon_seconds": summary["horizon_seconds"],
        }

        if not summary["minimum_split_counts_satisfied"]:
            rejected.append(
                {
                    **identity,
                    "reason": "INSUFFICIENT_SPLIT_EXAMPLES",
                }
            )

            continue

        partitions = selected.get(
            key,
            {
                "TRAINING": [],
                "VALIDATION": [],
            },
        )

        try:
            result = prepare_group(
                summary=summary,
                training_examples=partitions["TRAINING"],
                validation_examples=partitions["VALIDATION"],
                snapshots=snapshots,
                dataset_sha256=dataset["dataset_sha256"],
                split_sha256=split["split_sha256"],
            )

        except (ValueError, KeyError, TypeError) as error:
            rejected.append(
                {
                    **identity,
                    "reason": "INCOMPATIBLE_MODEL_INPUTS",
                    "detail": str(error),
                }
            )

            continue

        prepared.append(result)

    return OperationalMLInputs(
        source_origin=dataset["source_origin"],
        dataset_sha256=dataset["dataset_sha256"],
        split_sha256=split["split_sha256"],
        groups=tuple(prepared),
        rejected_groups=tuple(rejected),
    )


def load_json(path: str | Path) -> dict:
    """Read a locally generated operational artifact."""

    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main() -> None:
    """Inspect operational ML readiness."""

    parser = argparse.ArgumentParser(description="Prepare GeoNex operational ML inputs")

    parser.add_argument(
        "--dataset",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--split",
        required=True,
        type=Path,
    )

    args = parser.parse_args()

    result = build_operational_ml_inputs(
        dataset=load_json(args.dataset),
        split=load_json(args.split),
    )

    print(
        json.dumps(
            result.summary(),
            indent=4,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
