"""Chronological and target-aware splitting for C3 operational datasets."""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from components.c3_forecasting.live_data_readiness import (
    validate_forecast_origin,
)
from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
)
from components.c3_forecasting.live_snapshot_service import (
    verify_snapshot_integrity,
)
from components.c3_forecasting.operational_dataset_builder import (
    DATASET_VERSION,
    OperationalDatasetConfig,
    generate_forecast_origins,
)


OPERATIONAL_SPLIT_VERSION = "operational-dataset-split-1.0.0"

PARTITIONS = (
    "TRAINING",
    "VALIDATION",
    "TEST",
)


class OperationalSplitConfig(BaseModel):
    """Configurable chronological partition and sufficiency policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = "1.0.0"

    training_fraction: FiniteFloat = Field(
        default=0.60,
        gt=0,
        lt=1,
    )

    validation_fraction: FiniteFloat = Field(
        default=0.20,
        gt=0,
        lt=1,
    )

    embargo_seconds: int = Field(
        default=0,
        ge=0,
    )

    minimum_training_examples: int = Field(
        default=30,
        ge=2,
    )

    minimum_validation_examples: int = Field(
        default=15,
        ge=2,
    )

    minimum_test_examples: int = Field(
        default=30,
        ge=2,
    )

    @model_validator(mode="after")
    def validate_fractions(self):

        if (
            self.training_fraction
            + self.validation_fraction
            >= 1.0
        ):
            raise ValueError(
                "Training and validation fractions must leave test data"
            )

        return self


def parse_timestamp(value: str) -> datetime:
    """Parse and normalize a dataset timestamp."""

    return validate_forecast_origin(
        datetime.fromisoformat(value)
    )


def verify_dataset_integrity(
    dataset: dict[str, Any],
) -> None:
    """Verify the operational dataset checksum and version."""

    if dataset.get("dataset_version") != DATASET_VERSION:
        raise ValueError(
            "Unsupported operational dataset version"
        )

    payload = {
        key: value
        for key, value in dataset.items()
        if key != "dataset_sha256"
    }

    if dataset.get("dataset_sha256") != canonical_sha256(
        payload
    ):
        raise ValueError(
            "Operational dataset checksum mismatch"
        )

    if dataset["planned_example_count"] != len(
        dataset["examples"]
    ):
        raise ValueError(
            "Dataset planned example count mismatch"
        )

    if dataset["feature_snapshot_count"] != len(
        dataset["feature_snapshots"]
    ):
        raise ValueError(
            "Dataset feature snapshot count mismatch"
        )

    if dataset["available_example_count"] != sum(
        row["example_available"]
        for row in dataset["examples"]
    ):
        raise ValueError(
            "Dataset available example count mismatch"
        )

    if dataset["chronological_split_completed"]:
        raise ValueError(
            "Dataset has already been partitioned"
        )

    for name in (
        "model_training_authorized",
        "models_trained",
        "predictions_generated",
        "production_approval",
    ):
        if dataset.get(name) is not False:
            raise ValueError(
                f"Unexpected dataset authorization state: {name}"
            )


def build_snapshot_index(
    dataset: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Index independently checksummed feature snapshots."""

    index = {}

    for snapshot in dataset["feature_snapshots"]:

        verify_snapshot_integrity(snapshot)

        if snapshot["source_origin"] != dataset["source_origin"]:
            raise ValueError(
                "Dataset contains mixed snapshot sources"
            )

        checksum = snapshot["snapshot_sha256"]

        if checksum in index:
            raise ValueError(
                "Duplicate feature snapshot checksum"
            )

        index[checksum] = snapshot

    return index


def validate_dataset_rows(
    *,
    dataset: dict[str, Any],
    config: OperationalDatasetConfig,
    snapshot_index: dict[str, dict[str, Any]],
    origins: tuple[datetime, ...],
) -> None:
    """Validate row identity, target timestamps and feature references."""

    allowed_origins = set(origins)

    allowed_horizons = set(
        config.horizons_seconds
    )

    cutoff = validate_forecast_origin(
        config.label_cutoff,
    )

    seen_example_ids = set()
    known_actuals = {}

    for row in dataset["examples"]:

        if row["source_origin"] != dataset["source_origin"]:
            raise ValueError(
                "Dataset contains mixed example sources"
            )

        if row["partition"] != "UNASSIGNED":
            raise ValueError(
                "Example already contains a partition assignment"
            )

        origin = parse_timestamp(
            row["forecast_origin"],
        )

        target_at = parse_timestamp(
            row["target_at"],
        )

        horizon = row["horizon_seconds"]

        if origin not in allowed_origins:
            raise ValueError(
                "Example forecast origin is outside the configured grid"
            )

        if horizon not in allowed_horizons:
            raise ValueError(
                "Example contains an unconfigured horizon"
            )

        if target_at != origin + timedelta(
            seconds=horizon,
        ):
            raise ValueError(
                "Example target horizon mismatch"
            )

        expected_id = canonical_sha256({
            "source_origin": row["source_origin"],
            "zone_id": row["zone_id"],
            "sensor_instance_id": row["sensor_instance_id"],
            "forecast_origin": row["forecast_origin"],
            "horizon_seconds": horizon,
        })

        if row["example_id"] != expected_id:
            raise ValueError(
                "Dataset example identity mismatch"
            )

        if expected_id in seen_example_ids:
            raise ValueError(
                "Duplicate dataset example"
            )

        seen_example_ids.add(expected_id)

        snapshot = snapshot_index.get(
            row["feature_snapshot_sha256"]
        )

        if snapshot is None:
            raise ValueError(
                "Referenced feature snapshot is missing"
            )

        if parse_timestamp(
            snapshot["forecast_origin"]
        ) != origin:
            raise ValueError(
                "Example feature snapshot timestamp mismatch"
            )

        matching_rows = [
            feature_row
            for feature_row in snapshot["feature_rows"]
            if (
                feature_row["zone_id"] == row["zone_id"]
                and feature_row["sensor_instance_id"]
                == row["sensor_instance_id"]
            )
        ]

        if len(matching_rows) > 1:
            raise ValueError(
                "Duplicate target sensor feature row"
            )

        if bool(matching_rows) != row["feature_row_available"]:
            raise ValueError(
                "Example feature availability mismatch"
            )

        if matching_rows:

            feature_row = matching_rows[0]

            for name in (
                "family",
                "canonical_unit",
                "calibration_version",
            ):
                if feature_row[name] != row[name]:
                    raise ValueError(
                        f"Example sensor metadata mismatch: {name}"
                    )

        expected_availability = (
            row["feature_row_available"]
            and row["actual_eligible"]
        )

        if row["example_available"] != expected_availability:
            raise ValueError(
                "Example availability mismatch"
            )

        if not row["actual_eligible"]:
            continue

        if (
            row["actual_is_estimated"]
            or row["actual_status"] != "ACTUAL_AVAILABLE"
        ):
            raise ValueError(
                "Ineligible actual marked as eligible"
            )

        value = row["actual_value"]

        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
        ):
            raise ValueError(
                "Invalid eligible actual value"
            )

        if (
            not row["actual_observation_id"]
            or not row["actual_event_id"]
            or row["actual_observed_at"] is None
            or row["actual_available_at"] is None
            or row["actual_stored_at"] is None
        ):
            raise ValueError(
                "Eligible actual provenance is incomplete"
            )

        observed_at = parse_timestamp(
            row["actual_observed_at"],
        )

        available_at = parse_timestamp(
            row["actual_available_at"],
        )

        stored_at = parse_timestamp(
            row["actual_stored_at"],
        )

        if observed_at != target_at:
            raise ValueError(
                "Actual observation target mismatch"
            )

        if (
            target_at >= cutoff
            or available_at > cutoff
            or available_at < observed_at
            or available_at < stored_at
        ):
            raise ValueError(
                "Actual observation availability is invalid"
            )

        actual_identity = (
            row["source_origin"],
            row["zone_id"],
            row["sensor_instance_id"],
            target_at,
            row["actual_event_id"],
            value,
        )

        actual_id = row["actual_observation_id"]

        if (
            actual_id in known_actuals
            and known_actuals[actual_id] != actual_identity
        ):
            raise ValueError(
                "Conflicting actual observation identity"
            )

        known_actuals[actual_id] = actual_identity


def calculate_split_boundaries(
    origins: tuple[datetime, ...],
    config: OperationalSplitConfig,
) -> tuple[datetime, datetime] | None:
    """Calculate shared chronological boundaries from planned origins."""

    count = len(origins)

    if count < 3:
        return None

    training_count = min(
        count - 2,
        max(
            1,
            int(count * config.training_fraction),
        ),
    )

    validation_count = min(
        count - training_count - 1,
        max(
            1,
            int(count * config.validation_fraction),
        ),
    )

    validation_start = origins[
        training_count
    ]

    test_start = origins[
        training_count + validation_count
    ]

    return validation_start, test_start


def determine_assignment(
    *,
    row: dict[str, Any],
    boundaries: tuple[datetime, datetime] | None,
    config: OperationalSplitConfig,
) -> dict[str, Any]:
    """Assign one example or purge it at a chronological boundary."""

    assignment = {
        "example_id": row["example_id"],
        "source_origin": row["source_origin"],
        "zone_id": row["zone_id"],
        "sensor_instance_id": row["sensor_instance_id"],
        "family": row["family"],
        "canonical_unit": row["canonical_unit"],
        "calibration_version": row["calibration_version"],
        "horizon_seconds": row["horizon_seconds"],
        "forecast_origin": row["forecast_origin"],
        "target_at": row["target_at"],
        "planned_partition": "UNASSIGNED",
        "partition": "UNASSIGNED",
        "reason": None,
    }

    if boundaries is None:

        assignment["reason"] = "INSUFFICIENT_FORECAST_ORIGINS"

        return assignment

    validation_start, test_start = boundaries

    origin = parse_timestamp(
        row["forecast_origin"]
    )

    target_at = parse_timestamp(
        row["target_at"]
    )

    boundary = None

    if origin < validation_start:

        partition = "TRAINING"
        boundary = validation_start

    elif origin < test_start:

        partition = "VALIDATION"
        boundary = test_start

    else:

        partition = "TEST"

    assignment["planned_partition"] = partition

    if boundary is not None:

        effective_boundary = boundary - timedelta(
            seconds=config.embargo_seconds,
        )

        if target_at >= effective_boundary:

            assignment["partition"] = "PURGED"

            assignment["reason"] = (
                "TARGET_CROSSES_PARTITION_BOUNDARY"
            )

            return assignment

        if row["actual_eligible"]:

            available_at = parse_timestamp(
                row["actual_available_at"]
            )

            if available_at >= effective_boundary:

                assignment["partition"] = "PURGED"

                assignment["reason"] = (
                    "ACTUAL_AVAILABLE_AFTER_PARTITION_BOUNDARY"
                )

                return assignment

    if not row["example_available"]:

        assignment["partition"] = "UNAVAILABLE"

        assignment["reason"] = (
            "FEATURE_ROW_UNAVAILABLE"
            if not row["feature_row_available"]
            else row["actual_status"]
        )

        return assignment

    assignment["partition"] = partition

    return assignment


def summarize_split_groups(
    assignments: list[dict[str, Any]],
    config: OperationalSplitConfig,
) -> list[dict[str, Any]]:
    """Summarize split sufficiency per target sensor and horizon."""

    grouped = {}

    for row in assignments:

        key = (
            row["source_origin"],
            row["zone_id"],
            row["sensor_instance_id"],
            row["horizon_seconds"],
        )

        grouped.setdefault(
            key,
            [],
        ).append(row)

    summaries = []

    for key, group in sorted(grouped.items()):

        source, zone, sensor, horizon = key

        metadata = {
            (
                row["family"],
                row["canonical_unit"],
                row["calibration_version"],
            )
            for row in group
        }

        if len(metadata) != 1:
            raise ValueError(
                "Inconsistent target metadata within split group"
            )

        family, unit, calibration = next(
            iter(metadata)
        )

        counts = Counter(
            row["partition"]
            for row in group
        )

        planned_counts = Counter(
            row["planned_partition"]
            for row in group
        )

        issues = []

        if counts["TRAINING"] < (
            config.minimum_training_examples
        ):
            issues.append("INSUFFICIENT_TRAINING_EXAMPLES")

        if counts["VALIDATION"] < (
            config.minimum_validation_examples
        ):
            issues.append("INSUFFICIENT_VALIDATION_EXAMPLES")

        if counts["TEST"] < (
            config.minimum_test_examples
        ):
            issues.append("INSUFFICIENT_TEST_EXAMPLES")

        summaries.append({
            "source_origin": source,
            "zone_id": zone,
            "sensor_instance_id": sensor,
            "family": family,
            "canonical_unit": unit,
            "calibration_version": calibration,
            "horizon_seconds": horizon,
            "planned_training_examples": planned_counts[
                "TRAINING"
            ],
            "planned_validation_examples": planned_counts[
                "VALIDATION"
            ],
            "planned_test_examples": planned_counts[
                "TEST"
            ],
            "training_examples": counts["TRAINING"],
            "validation_examples": counts["VALIDATION"],
            "test_examples": counts["TEST"],
            "purged_examples": counts["PURGED"],
            "unavailable_examples": counts["UNAVAILABLE"],
            "unassigned_examples": counts["UNASSIGNED"],
            "minimum_split_counts_satisfied": not issues,
            "issues": issues,
        })

    return summaries


def build_operational_dataset_split(
    *,
    dataset: dict[str, Any],
    config: OperationalSplitConfig | None = None,
) -> dict[str, Any]:
    """Create a deterministic split manifest referencing the parent dataset."""

    if config is None:
        config = OperationalSplitConfig()

    verify_dataset_integrity(dataset)

    dataset_config = OperationalDatasetConfig.model_validate(
        dataset["configuration"]
    )

    if dataset["source_origin"] != (
        dataset_config.source_origin.value
    ):
        raise ValueError(
            "Dataset configuration source mismatch"
        )

    origins = generate_forecast_origins(
        dataset_config,
    )

    if len(origins) != dataset["forecast_origin_count"]:
        raise ValueError(
            "Dataset forecast origin count mismatch"
        )

    snapshots = build_snapshot_index(dataset)

    validate_dataset_rows(
        dataset=dataset,
        config=dataset_config,
        snapshot_index=snapshots,
        origins=origins,
    )

    boundaries = calculate_split_boundaries(
        origins,
        config,
    )

    assignments = [
        determine_assignment(
            row=row,
            boundaries=boundaries,
            config=config,
        )
        for row in dataset["examples"]
    ]

    assignments.sort(
        key=lambda row: (
            row["forecast_origin"],
            row["zone_id"],
            row["sensor_instance_id"],
            row["horizon_seconds"],
        )
    )

    counts = Counter(
        row["partition"]
        for row in assignments
    )

    groups = summarize_split_groups(
        assignments,
        config,
    )

    sufficient_group_count = sum(
        group["minimum_split_counts_satisfied"]
        for group in groups
    )

    if dataset["available_example_count"] == 0:

        status = "NO_AVAILABLE_EXAMPLES"

    elif boundaries is None:

        status = "INSUFFICIENT_FORECAST_ORIGINS"

    elif sufficient_group_count == 0:

        status = "INSUFFICIENT_SPLIT_EVIDENCE"

    else:

        status = "SPLIT_GROUPS_AVAILABLE"

    report = {
        "split_version": OPERATIONAL_SPLIT_VERSION,
        "parent_dataset_sha256": dataset["dataset_sha256"],
        "source_origin": dataset["source_origin"],
        "status": status,
        "configuration": config.model_dump(mode="json"),
        "forecast_origin_count": len(origins),
        "validation_start": (
            boundaries[0].isoformat()
            if boundaries is not None
            else None
        ),
        "test_start": (
            boundaries[1].isoformat()
            if boundaries is not None
            else None
        ),
        "planned_example_count": len(assignments),
        "training_example_count": counts["TRAINING"],
        "validation_example_count": counts["VALIDATION"],
        "test_example_count": counts["TEST"],
        "purged_example_count": counts["PURGED"],
        "unavailable_example_count": counts["UNAVAILABLE"],
        "unassigned_example_count": counts["UNASSIGNED"],
        "group_count": len(groups),
        "sufficient_split_group_count": sufficient_group_count,
        "chronological_split_completed": boundaries is not None,
        "model_training_authorized": False,
        "models_trained": False,
        "production_approval": False,
        "groups": groups,
        "assignments": assignments,
    }

    report["split_sha256"] = canonical_sha256(report)

    return report


def write_split_report(
    report: dict[str, Any],
    output: str | Path,
) -> Path:
    """Persist the split report without modifying the parent dataset."""

    payload = {
        key: value
        for key, value in report.items()
        if key != "split_sha256"
    }

    if report.get("split_sha256") != canonical_sha256(payload):
        raise ValueError("Split report checksum mismatch")

    path = Path(output)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    encoded = json.dumps(
        report,
        indent=2,
        allow_nan=False,
    )

    with path.open(
        "x",
        encoding="utf-8",
    ) as stream:

        stream.write(encoded)
        stream.write("\n")

    return path


def main(
    argv: list[str] | None = None,
) -> int:
    """Create an operational chronological dataset split."""

    parser = argparse.ArgumentParser(
        description="Split an operational C3 historical dataset"
    )

    parser.add_argument(
        "--dataset",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    arguments = parser.parse_args(argv)

    try:

        dataset = json.loads(
            arguments.dataset.read_text(
                encoding="utf-8-sig",
            )
        )

        config = (
            OperationalSplitConfig.model_validate_json(
                arguments.config.read_text(
                    encoding="utf-8-sig",
                )
            )
            if arguments.config is not None
            else OperationalSplitConfig()
        )

        report = build_operational_dataset_split(
            dataset=dataset,
            config=config,
        )

        output = write_split_report(
            report,
            arguments.output,
        )

        summary = {
            key: value
            for key, value in report.items()
            if key != "assignments"
        }

        print(
            json.dumps(
                summary,
                indent=4,
            )
        )

        print(
            f"Operational dataset split: {output}"
        )

        return 0

    except (OSError, ValueError) as error:

        print(
            f"[ERROR] {error}",
            file=sys.stderr,
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())