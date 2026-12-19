"""Train research environmental reference profiles from real targets."""

import argparse
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from components.c3_forecasting.adaptive_environmental_thresholds import (
    AdaptiveThresholdConfig,
    build_threshold_report,
    finite_number,
    parse_timestamp,
    positive_integer,
    read_reference_records,
    required_text,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalDataset,
    EnvironmentalPartition,
    load_environmental_dataset,
)
from components.c3_forecasting.environmental_horizon_capability import (
    file_sha256,
)

ADAPTER_VERSION = "environmental-threshold-training-1.0.0"

TRAINING_PARTITION = "TRAINING"


def training_target_key(
    row_id: str,
    sensor_instance_id: str,
    horizon_seconds: int,
) -> tuple[str, str, int]:
    """Identify one forecasting target without using its value."""

    return (
        required_text(
            row_id,
            "Feature row ID",
        ),
        required_text(
            sensor_instance_id,
            "Sensor ID",
        ),
        positive_integer(
            horizon_seconds,
            "Forecast horizon",
        ),
    )


def partition_training_records(
    partition: EnvironmentalPartition,
    *,
    training_boundary: datetime,
):
    """Expose only targets from a chronological training partition."""

    boundary = parse_timestamp(training_boundary)

    if partition.partition != TRAINING_PARTITION:
        raise ValueError("Only the TRAINING partition may learn thresholds")

    group = partition.group

    for (
        row_id,
        origin,
        target,
        available,
        observation_id,
        value,
    ) in zip(
        partition.row_ids,
        partition.forecast_origins,
        partition.target_timestamps,
        partition.actual_available_timestamps,
        partition.actual_observation_ids,
        partition.y,
        strict=True,
    ):
        origin = parse_timestamp(origin)

        target = parse_timestamp(target)

        available = parse_timestamp(available)

        if origin >= boundary or target >= boundary or available >= boundary:
            raise ValueError("Training target crosses validation boundary")

        if target != origin + timedelta(seconds=group.horizon_seconds):
            raise ValueError("Training target horizon mismatch")

        key = training_target_key(
            row_id,
            group.sensor_instance_id,
            group.horizon_seconds,
        )

        yield (
            key,
            {
                "row_id": row_id,
                "zone_id": group.zone_id,
                "sensor_instance_id": (group.sensor_instance_id),
                "family": group.family,
                "canonical_unit": group.canonical_unit,
                "horizon_seconds": group.horizon_seconds,
                "forecast_origin": origin,
                "target_at": target,
                "actual_available_at": available,
                "actual_observation_id": required_text(
                    observation_id,
                    "Actual observation ID",
                ),
                "actual_value": finite_number(
                    float(value),
                    "Training actual value",
                ),
            },
        )


def build_training_target_index(
    dataset: EnvironmentalDataset,
    *,
    training_boundary: datetime,
) -> dict[tuple[str, str, int], dict[str, Any]]:
    """Index the training targets without accessing test partitions."""

    index = {}

    groups = dataset.groups

    if isinstance(groups, Mapping):
        groups = groups.values()

    for group in groups:
        partition = dataset.get_partition(
            sensor_instance_id=group.sensor_instance_id,
            horizon_seconds=group.horizon_seconds,
            partition=TRAINING_PARTITION,
        )

        if partition.group.key != group.key:
            raise ValueError("Materialized training group identity mismatch")

        expected_identity = (
            group.zone_id,
            group.family,
            group.canonical_unit,
        )

        actual_identity = (
            partition.group.zone_id,
            partition.group.family,
            partition.group.canonical_unit,
        )

        if actual_identity != expected_identity:
            raise ValueError("Materialized sensor metadata mismatch")

        for key, record in partition_training_records(
            partition,
            training_boundary=training_boundary,
        ):
            if key in index:
                raise ValueError("Duplicate training target identity")

            index[key] = record

    return index


def match_original_target(
    original: dict[str, Any],
    training: dict[str, Any],
    *,
    source_id: str,
    training_boundary: datetime,
) -> dict[str, Any]:
    """Recover the real observation timestamp and value."""

    boundary = parse_timestamp(training_boundary)

    if original.get("group_id") != source_id:
        raise ValueError("Original target research source mismatch")

    if original.get("target_status") != "AVAILABLE":
        raise ValueError("Original training target is not available")

    if original.get("target_kind") != ("FUTURE_SENSOR_VALUE"):
        raise ValueError("Unsupported training target kind")

    if original.get("production_approval") is not False:
        raise ValueError("Unexpected operational target approval")

    if original.get("landslide_event_label") is not None:
        raise ValueError("Unexpected landslide event label")

    identity_fields = (
        "row_id",
        "sensor_instance_id",
        "zone_id",
        "family",
        "canonical_unit",
        "horizon_seconds",
        "actual_observation_id",
    )

    for field in identity_fields:
        if original.get(field) != training[field]:
            raise ValueError(f"Original target identity mismatch: {field}")

    origin = parse_timestamp(original["forecast_origin"])

    target = parse_timestamp(original["target_at"])

    observed_at = parse_timestamp(original["actual_observed_at"])

    available_at = parse_timestamp(original["actual_assumed_available_at"])

    if origin != training["forecast_origin"]:
        raise ValueError("Original forecast origin mismatch")

    if target != training["target_at"]:
        raise ValueError("Original requested target timestamp mismatch")

    if available_at != training["actual_available_at"]:
        raise ValueError("Original availability timestamp mismatch")

    if not origin < observed_at:
        raise ValueError("Actual target must follow forecast origin")

    if available_at < observed_at:
        raise ValueError("Actual availability precedes observation")

    if (
        origin >= boundary
        or target >= boundary
        or observed_at >= boundary
        or available_at >= boundary
    ):
        raise ValueError("Original observation crosses training boundary")

    value = finite_number(
        original["actual_value"],
        "Original actual value",
    )

    if value != training["actual_value"]:
        raise ValueError("Original target value mismatch")

    # These are curated measured research targets.
    # Their underlying deployment metadata and historical
    # availability assumptions remain provisional.
    return {
        "source_id": source_id,
        "zone_id": training["zone_id"],
        "sensor_instance_id": training["sensor_instance_id"],
        "family": training["family"],
        "canonical_unit": training["canonical_unit"],
        "observation_id": training["actual_observation_id"],
        "partition": "TRAIN",
        "data_purpose": "RESEARCH",
        "observed_at": observed_at.isoformat(),
        "available_at": available_at.isoformat(),
        "value": value,
        "eligible_reference": True,
        "is_estimated": False,
        "measurement_semantics_verified": original.get(
            "measurement_semantics_verified",
            False,
        ),
    }


def recover_training_observations(
    target_records,
    *,
    training_index: dict,
    source_id: str,
    training_boundary: datetime,
):
    """Join original target records to their training identities."""

    matched = set()

    for original in target_records:
        key = training_target_key(
            original["row_id"],
            original["sensor_instance_id"],
            original["horizon_seconds"],
        )

        # Do not use actual values from validation or test targets.
        if key not in training_index:
            continue

        if key in matched:
            raise ValueError("Duplicate original training target")

        record = match_original_target(
            original,
            training_index[key],
            source_id=source_id,
            training_boundary=training_boundary,
        )

        matched.add(key)

        yield record

    if len(matched) != len(training_index):
        raise ValueError("Some training targets have no original observation")


def verify_target_file(
    target_file: str | Path,
    split_manifest: dict[str, Any],
) -> str:
    """Verify the original target file against the split manifest."""

    manifest_hash = required_text(
        split_manifest.get("parent_target_file_sha256"),
        "Original target file checksum",
    )

    actual_hash = file_sha256(target_file)

    if actual_hash != manifest_hash.lower():
        raise ValueError("Original target file checksum mismatch")

    return actual_hash


def validate_split_manifest(
    manifest: dict[str, Any],
) -> None:
    """Require a completed research dataset split."""

    if manifest.get("split_version") != ("environmental-split-1.0.0"):
        raise ValueError("Unsupported environmental split version")

    if manifest.get("status") != "COMPLETED":
        raise ValueError("Environmental split is incomplete")

    if manifest.get("data_purpose") != "RESEARCH":
        raise ValueError("Only research split data is supported")

    if manifest.get("production_approval") is not False:
        raise ValueError("Unexpected split production approval")


def train_environmental_thresholds(
    *,
    dataset_directory: str | Path,
    split_directory: str | Path,
    original_target_file: str | Path,
    config: AdaptiveThresholdConfig | None = None,
    as_of: str | datetime | None = None,
) -> dict[str, Any]:
    """Learn reference thresholds from verified training data."""

    split_directory = Path(split_directory)

    split_manifest_path = split_directory / "split_manifest.json"

    manifest = json.loads(split_manifest_path.read_text(encoding="utf-8-sig"))

    validate_split_manifest(manifest)

    split_hash = file_sha256(split_manifest_path)

    original_target_hash = verify_target_file(
        original_target_file,
        manifest,
    )

    training_boundary = parse_timestamp(manifest["boundaries"]["validation_start"])

    reference_as_of = parse_timestamp(as_of) if as_of is not None else training_boundary

    if reference_as_of > training_boundary:
        raise ValueError("Reference as-of exceeds training boundary")

    source_id = required_text(
        manifest.get("group_id"),
        "Research group ID",
    )

    dataset = load_environmental_dataset(
        dataset_directory=dataset_directory,
        split_directory=split_directory,
        include_test=False,
    )

    dataset_summary = dataset.summary()

    if dataset_summary.get("test_access_enabled") is not False:
        raise ValueError("Independent test access must remain disabled")

    if dataset_summary.get("split_manifest_sha256") != (split_hash):
        raise ValueError("Loaded dataset split identity mismatch")

    if dataset_summary.get("parent_dataset_sha256") != (manifest["parent_dataset_sha256"]):
        raise ValueError("Loaded parent dataset identity mismatch")

    training_index = build_training_target_index(
        dataset,
        training_boundary=training_boundary,
    )

    expected_training_count = manifest["decision_counts"][TRAINING_PARTITION]

    if len(training_index) != expected_training_count:
        raise ValueError("Training target count mismatch")

    if not training_index:
        raise ValueError("No training reference observations available")

    report = build_threshold_report(
        recover_training_observations(
            read_reference_records(original_target_file),
            training_index=training_index,
            source_id=source_id,
            training_boundary=training_boundary,
        ),
        as_of=reference_as_of,
        config=config,
    )

    report.update(
        {
            "training_adapter_version": ADAPTER_VERSION,
            "source_id": source_id,
            "parent_dataset_sha256": manifest["parent_dataset_sha256"],
            "split_manifest_sha256": split_hash,
            "original_target_file_sha256": (original_target_hash),
            "training_boundary_exclusive": (training_boundary.isoformat()),
            "training_target_rows": len(training_index),
            "reference_time_basis": ("ACTUAL_OBSERVATION_TIMESTAMP"),
            "availability_time_basis": ("ASSUMED_RESEARCH_AVAILABILITY"),
            "reference_sampling_basis": ("UNIQUE_ELIGIBLE_TRAINING_TARGET_OBSERVATIONS"),
            "source_metadata_verified": False,
            "validation_targets_used": False,
            "independent_test_targets_used": False,
            "landslide_event_labels_used": False,
            "hazard_threshold_validated": False,
            "automatic_warning_authorized": False,
            "production_approval": False,
        }
    )

    return report


def main() -> None:
    """Generate real-data research reference thresholds."""

    parser = argparse.ArgumentParser(
        description=("GeoNex C3 real-data environmental threshold training")
    )

    parser.add_argument(
        "--dataset-directory",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--split-directory",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--original-target-file",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--as-of",
    )

    parser.add_argument(
        "--lookback-days",
        type=int,
        default=90,
    )

    parser.add_argument(
        "--minimum-observations",
        type=int,
        default=100,
    )

    parser.add_argument(
        "--minimum-observed-days",
        type=int,
        default=14,
    )

    parser.add_argument(
        "--minimum-distinct-values",
        type=int,
        default=3,
    )

    parser.add_argument(
        "--maximum-latest-age-days",
        type=int,
        default=7,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    config = AdaptiveThresholdConfig(
        lookback_days=args.lookback_days,
        minimum_observations=args.minimum_observations,
        minimum_observed_days=args.minimum_observed_days,
        minimum_distinct_values=args.minimum_distinct_values,
        maximum_latest_age_days=args.maximum_latest_age_days,
    )

    report = train_environmental_thresholds(
        dataset_directory=args.dataset_directory,
        split_directory=args.split_directory,
        original_target_file=args.original_target_file,
        config=config,
        as_of=args.as_of,
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open(
        "x",
        encoding="utf-8",
    ) as stream:
        json.dump(
            report,
            stream,
            indent=4,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {key: value for key, value in report.items() if key != "sensors"}

    print(json.dumps(summary, indent=4))

    print(f"Real-data reference threshold report: {args.output}")


if __name__ == "__main__":
    main()
