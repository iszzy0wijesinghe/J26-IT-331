"""Leakage-aware chronological splitting for environmental research."""

import argparse
import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from components.c3_forecasting.environmental_split_config import (
    EnvironmentalSplitConfig,
    load_environmental_split_config,
)

PARTITIONS = (
    "TRAINING",
    "VALIDATION",
    "TEST",
)

DECISIONS = (
    "TRAINING",
    "VALIDATION",
    "TEST",
    "PURGED",
    "UNAVAILABLE",
)

TARGET_STATUSES = (
    "AVAILABLE",
    "PENDING",
    "OUTSIDE_SOURCE_SPAN",
    "MISSING",
    "AMBIGUOUS",
    "UNAVAILABLE",
    "NOT_AVAILABLE_AS_OF",
)


def parse_timestamp(value: str) -> datetime:
    """Parse a timezone-aware timestamp and normalize it to UTC."""

    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string")

    timestamp = datetime.fromisoformat(value)

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")

    return timestamp.astimezone(UTC)


def file_sha256(path: Path) -> str:
    """Calculate a file checksum without loading it into memory."""

    digest = hashlib.sha256()

    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)

    return digest.hexdigest()


def read_json(path: Path) -> dict:
    """Read a JSON object."""

    result = json.loads(path.read_text(encoding="utf-8-sig"))

    if not isinstance(result, dict):
        raise ValueError(f"Expected JSON object: {path}")

    return result


def read_jsonl(path: Path):
    """Stream compressed JSON records."""

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as handle:
        for line_number, line in enumerate(handle, start=1):
            record = json.loads(line)

            if not isinstance(record, dict):
                raise ValueError(f"Invalid JSON record at line {line_number}")

            yield record


def validate_checksum(
    path: Path,
    expected: str,
) -> None:
    """Reject missing or modified input artifacts."""

    if not isinstance(expected, str) or len(expected) != 64:
        raise ValueError(f"Invalid expected checksum: {path.name}")

    if not path.is_file():
        raise FileNotFoundError(path)

    actual = file_sha256(path)

    if actual.lower() != expected.lower():
        raise ValueError(f"Checksum mismatch for {path.name}")


@dataclass(frozen=True, slots=True)
class SplitBoundaries:
    """Chronological boundaries shared across every target group."""

    first_origin: datetime
    validation_start: datetime
    test_start: datetime
    last_origin: datetime

    training_origins: int
    validation_origins: int
    test_origins: int

    def partition_for(
        self,
        origin: datetime,
    ) -> str:
        """Return the partition associated with an origin."""

        if not self.first_origin <= origin <= self.last_origin:
            raise ValueError("Origin outside the configured split boundaries")

        if origin < self.validation_start:
            return "TRAINING"

        if origin < self.test_start:
            return "VALIDATION"

        return "TEST"

    def next_boundary_for(
        self,
        partition: str,
    ) -> datetime | None:
        """Return the next partition boundary."""

        if partition == "TRAINING":
            return self.validation_start

        if partition == "VALIDATION":
            return self.test_start

        if partition == "TEST":
            return None

        raise ValueError(f"Unknown partition: {partition}")

    def summary(self) -> dict:
        """Return serializable boundary information."""

        return {
            "first_origin": self.first_origin.isoformat(),
            "validation_start": self.validation_start.isoformat(),
            "test_start": self.test_start.isoformat(),
            "last_origin": self.last_origin.isoformat(),
            "training_origins": self.training_origins,
            "validation_origins": self.validation_origins,
            "test_origins": self.test_origins,
        }


@dataclass(frozen=True, slots=True)
class TargetDecision:
    """Partition assignment or exclusion reason."""

    origin_partition: str
    decision: str
    reason: str | None = None


def build_split_boundaries(
    origins: list[datetime],
    config: EnvironmentalSplitConfig,
) -> SplitBoundaries:
    """Build boundaries from all distinct forecast origins."""

    if not origins:
        raise ValueError("No forecast origins supplied")

    for origin in origins:
        if origin.tzinfo is None or origin.utcoffset() is None:
            raise ValueError("Forecast origins must be timezone-aware")

    ordered = sorted({origin.astimezone(UTC) for origin in origins})

    total = len(ordered)

    training_count = total * config.training_percent // 100

    validation_end = total * (config.training_percent + config.validation_percent) // 100

    validation_count = validation_end - training_count

    test_count = total - validation_end

    minimum = config.minimum_origins_per_partition

    if (
        min(
            training_count,
            validation_count,
            test_count,
        )
        < minimum
    ):
        raise ValueError("Insufficient forecast origins for chronological splitting")

    return SplitBoundaries(
        first_origin=ordered[0],
        validation_start=ordered[training_count],
        test_start=ordered[validation_end],
        last_origin=ordered[-1],
        training_origins=training_count,
        validation_origins=validation_count,
        test_origins=test_count,
    )


def assign_target(
    target: dict,
    *,
    boundaries: SplitBoundaries,
    label_cutoff: datetime,
) -> TargetDecision:
    """Assign a target without crossing chronological boundaries."""

    origin = parse_timestamp(target["forecast_origin"])

    target_at = parse_timestamp(target["target_at"])

    horizon = target["horizon_seconds"]

    if type(horizon) is not int or horizon <= 0:
        raise ValueError("Invalid target forecasting horizon")

    expected_target_at = origin + timedelta(seconds=horizon)

    if target_at != expected_target_at:
        raise ValueError("Target timestamp does not match forecasting horizon")

    if target.get("target_kind") != "FUTURE_SENSOR_VALUE":
        raise ValueError("Unsupported target kind")

    if target.get("landslide_event_label") is not None:
        raise ValueError("Unexpected landslide label in environmental dataset")

    if target.get("production_approval") is not False:
        raise ValueError("Target must remain research-only")

    partition = boundaries.partition_for(origin)

    status = target["target_status"]

    if status not in TARGET_STATUSES:
        raise ValueError(f"Unknown target status: {status}")

    if status != "AVAILABLE":
        return TargetDecision(
            origin_partition=partition,
            decision="UNAVAILABLE",
            reason=status,
        )

    value = target.get("actual_value")

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Available target must have a finite numeric value")

    actual_id = target.get("actual_observation_id")

    if not isinstance(actual_id, str) or not actual_id:
        raise ValueError("Available target has no observation identity")

    observed_at = parse_timestamp(target["actual_observed_at"])

    available_at = parse_timestamp(target["actual_assumed_available_at"])

    if observed_at != target_at:
        raise ValueError("Actual observation violates exact target alignment")

    if target.get("alignment_error_seconds") != 0:
        raise ValueError("Nonzero alignment error in exact target dataset")

    if available_at < observed_at:
        raise ValueError("Actual availability precedes observation time")

    if observed_at > label_cutoff or available_at > label_cutoff:
        raise ValueError("Available target exceeds dataset label cutoff")

    next_boundary = boundaries.next_boundary_for(partition)

    if next_boundary is not None:
        if target_at >= next_boundary:
            return TargetDecision(
                origin_partition=partition,
                decision="PURGED",
                reason="TARGET_CROSSES_PARTITION_BOUNDARY",
            )

        if available_at >= next_boundary:
            return TargetDecision(
                origin_partition=partition,
                decision="PURGED",
                reason="TARGET_AVAILABLE_AFTER_PARTITION_BOUNDARY",
            )

    return TargetDecision(
        origin_partition=partition,
        decision=partition,
    )


def validate_parent_manifests(
    feature_manifest: dict,
    target_manifest: dict,
) -> None:
    """Validate research lineage and compatible dataset identities."""

    for manifest in (
        feature_manifest,
        target_manifest,
    ):
        if manifest.get("status") != "COMPLETED":
            raise ValueError("Input dataset is not completed")

        if manifest.get("data_purpose") != "RESEARCH":
            raise ValueError("Only research datasets are supported")

    if feature_manifest.get("future_targets_included") is not False:
        raise ValueError("Feature dataset contains future target information")

    if feature_manifest.get("landslide_labels_included") is not False:
        raise ValueError("Unexpected landslide labels in feature dataset")

    if target_manifest.get("landslide_event_labels_included") is not False:
        raise ValueError("Unexpected landslide labels in target dataset")

    if target_manifest.get("target_alignment_policy") != "EXACT":
        raise ValueError("Only exact target alignment is supported")

    feature_identity = feature_manifest.get("dataset_sha256")

    if not isinstance(feature_identity, str) or len(feature_identity) != 64:
        raise ValueError("Missing feature dataset identity")

    if feature_identity != target_manifest.get("parent_dataset_sha256"):
        raise ValueError("Parent feature dataset identity mismatch")

    for field in (
        "group_id",
        "configuration_identity",
        "source_file_sha256",
    ):
        if (
            field not in feature_manifest
            or field not in target_manifest
            or feature_manifest[field] != target_manifest[field]
        ):
            raise ValueError(f"Dataset manifest mismatch: {field}")

    if (
        feature_manifest["row_count"] != target_manifest["parent_row_count"]
        or feature_manifest["row_count"] != target_manifest["completed_rows"]
    ):
        raise ValueError("Manifest feature row counts do not match")


def load_feature_origins(
    feature_path: Path,
    *,
    manifest: dict,
) -> dict[str, datetime]:
    """Load feature identities and validate feature vector dimensions."""

    row_origins = {}
    seen_origins = set()

    feature_count = manifest["feature_count"]

    if (
        type(feature_count) is not int
        or feature_count <= 0
        or len(manifest["feature_schema"]) != feature_count
    ):
        raise ValueError("Invalid feature schema dimensions")

    for record in read_jsonl(feature_path):
        row_id = record["row_id"]

        if not isinstance(row_id, str) or not row_id:
            raise ValueError("Invalid feature row identity")

        if row_id in row_origins:
            raise ValueError("Duplicate feature row identity")

        if record["group_id"] != manifest["group_id"]:
            raise ValueError("Feature row group mismatch")

        origin = parse_timestamp(record["forecast_origin"])

        history_start = parse_timestamp(record["history_start"])

        if history_start > origin:
            raise ValueError("Feature history starts after forecast origin")

        if origin in seen_origins:
            raise ValueError("Duplicate environmental forecast origin")

        feature_values = record["feature_values"]

        if not isinstance(feature_values, list) or len(feature_values) != feature_count:
            raise ValueError("Feature vector length mismatch")

        row_origins[row_id] = origin
        seen_origins.add(origin)

    if len(row_origins) != manifest["row_count"]:
        raise ValueError("Feature row count does not match manifest")

    return row_origins


def expected_target_groups(
    manifest: dict,
) -> set[tuple[str, int]]:
    """Read the expected sensor-horizon groups."""

    horizons = manifest["candidate_horizons_seconds"]

    if (
        not horizons
        or any(type(horizon) is not int or horizon <= 0 for horizon in horizons)
        or len(set(horizons)) != len(horizons)
    ):
        raise ValueError("Invalid candidate horizons")

    groups = {
        (
            group["sensor_instance_id"],
            group["horizon_seconds"],
        )
        for group in manifest["groups"]
    }

    sensor_ids = {sensor_id for sensor_id, _ in groups}

    expected = {(sensor_id, horizon) for sensor_id in sensor_ids for horizon in horizons}

    if (
        groups != expected
        or len(groups) != manifest["target_group_count"]
        or len(groups) != len(manifest["groups"])
        or len(sensor_ids) != manifest["target_sensor_count"]
    ):
        raise ValueError("Incomplete target group matrix")

    return groups


def split_environmental_dataset(
    *,
    dataset_directory: str | Path,
    target_directory: str | Path,
    output_root: str | Path,
    config: EnvironmentalSplitConfig | None = None,
) -> Path:
    """Create an independently traceable research split artifact."""

    if config is None:
        config = load_environmental_split_config()

    dataset_directory = Path(dataset_directory)
    target_directory = Path(target_directory)
    output_root = Path(output_root)

    feature_manifest_path = dataset_directory / "dataset_manifest.json"

    target_manifest_path = target_directory / "target_manifest.json"

    feature_manifest = read_json(feature_manifest_path)

    target_manifest = read_json(target_manifest_path)

    validate_parent_manifests(
        feature_manifest,
        target_manifest,
    )

    feature_name = feature_manifest["feature_file"]
    target_name = target_manifest["target_file"]

    if feature_name != "feature_rows.jsonl.gz":
        raise ValueError("Unexpected feature filename")

    if target_name != "environmental_targets.jsonl.gz":
        raise ValueError("Unexpected target filename")

    feature_path = dataset_directory / feature_name

    target_path = target_directory / target_name

    feature_file_info = feature_manifest["files"][feature_name]

    feature_checksum = (
        feature_file_info["sha256"] if isinstance(feature_file_info, dict) else feature_file_info
    )

    validate_checksum(
        feature_path,
        feature_checksum,
    )

    validate_checksum(
        target_path,
        target_manifest["target_file_sha256"],
    )

    row_origins = load_feature_origins(
        feature_path,
        manifest=feature_manifest,
    )

    boundaries = build_split_boundaries(
        list(row_origins.values()),
        config,
    )

    label_cutoff = parse_timestamp(target_manifest["label_cutoff"])

    groups = expected_target_groups(target_manifest)

    expected_count = len(row_origins) * len(groups)

    if (
        expected_count != target_manifest["total_targets"]
        or expected_count != target_manifest["potential_targets"]
    ):
        raise ValueError("Expected target matrix size mismatch")

    output_root.mkdir(
        parents=True,
        exist_ok=True,
    )

    run_name = (
        "hh_environmental_split_"
        + datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        + "_"
        + uuid4().hex[:8]
    )

    output_directory = output_root / run_name

    decision_counts = Counter()
    origin_partition_counts = Counter()
    status_counts = Counter()
    purge_reasons = Counter()

    group_counts = defaultdict(Counter)
    seen_targets = set()

    actual_partitions = {}

    with TemporaryDirectory(
        dir=output_root,
        prefix=".environmental_split_",
    ) as temp_directory:
        temporary_output = Path(temp_directory) / run_name

        temporary_output.mkdir()

        split_path = temporary_output / "split_targets.jsonl.gz"

        with gzip.open(
            split_path,
            "wt",
            encoding="utf-8",
        ) as handle:
            for target in read_jsonl(target_path):
                row_id = target["row_id"]

                if row_id not in row_origins:
                    raise ValueError("Target references unknown feature row")

                origin = parse_timestamp(target["forecast_origin"])

                if origin != row_origins[row_id]:
                    raise ValueError("Target and feature origins do not match")

                if target["group_id"] != feature_manifest["group_id"]:
                    raise ValueError("Target group identity mismatch")

                group = (
                    target["sensor_instance_id"],
                    target["horizon_seconds"],
                )

                if group not in groups:
                    raise ValueError("Unexpected sensor-horizon group")

                identity = (
                    row_id,
                    *group,
                )

                if identity in seen_targets:
                    raise ValueError("Duplicate environmental target")

                seen_targets.add(identity)

                decision = assign_target(
                    target,
                    boundaries=boundaries,
                    label_cutoff=label_cutoff,
                )

                if decision.decision in PARTITIONS:
                    actual_key = (
                        target["sensor_instance_id"],
                        target["actual_observation_id"],
                    )

                    previous_partition = actual_partitions.get(actual_key)

                    if previous_partition is not None and previous_partition != decision.decision:
                        raise ValueError("Actual observation reused across partitions")

                    actual_partitions[actual_key] = decision.decision

                decision_counts[decision.decision] += 1

                origin_partition_counts[decision.origin_partition] += 1

                status_counts[target["target_status"]] += 1

                group_counts[group][decision.decision] += 1

                group_counts[group][f"ORIGIN_{decision.origin_partition}"] += 1

                if decision.decision == "PURGED":
                    purge_reasons[decision.reason] += 1

                output_record = {
                    **target,
                    "origin_partition": decision.origin_partition,
                    "split_decision": decision.decision,
                    "split_reason": decision.reason,
                }

                handle.write(
                    json.dumps(
                        output_record,
                        allow_nan=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )

                if len(seen_targets) % 25000 == 0:
                    print(
                        f"Processed {len(seen_targets)}/{expected_count} targets",
                        flush=True,
                    )

        if len(seen_targets) != expected_count:
            raise ValueError("Incomplete environmental target matrix")

        if status_counts["AVAILABLE"] != target_manifest["available_targets"]:
            raise ValueError("Available target count mismatch")

        unavailable_count = decision_counts["UNAVAILABLE"]

        if unavailable_count != target_manifest["unavailable_targets"]:
            raise ValueError("Unavailable target count mismatch")

        if dict(status_counts) != {
            status: count for status, count in target_manifest["status_counts"].items() if count
        }:
            raise ValueError("Target status distribution mismatch")

        group_summaries = []

        for sensor_id, horizon in sorted(groups):
            counts = group_counts[(sensor_id, horizon)]

            group_summaries.append(
                {
                    "sensor_instance_id": sensor_id,
                    "horizon_seconds": horizon,
                    "training_examples": counts["TRAINING"],
                    "validation_examples": counts["VALIDATION"],
                    "test_examples": counts["TEST"],
                    "purged_examples": counts["PURGED"],
                    "unavailable_examples": counts["UNAVAILABLE"],
                    "training_candidate_targets": counts["ORIGIN_TRAINING"],
                    "validation_candidate_targets": counts["ORIGIN_VALIDATION"],
                    "test_candidate_targets": counts["ORIGIN_TEST"],
                    "all_partitions_have_examples": all(
                        counts[partition] > 0 for partition in PARTITIONS
                    ),
                }
            )

        output_manifest = {
            "split_version": config.split_version,
            "created_at": datetime.now(UTC).isoformat(),
            "status": "COMPLETED",
            "data_purpose": "RESEARCH",
            "assessment_context": "RETROSPECTIVE",
            "parent_dataset_sha256": feature_manifest["dataset_sha256"],
            "feature_manifest_sha256": file_sha256(feature_manifest_path),
            "target_manifest_sha256": file_sha256(target_manifest_path),
            "parent_feature_file_sha256": feature_checksum,
            "parent_target_file_sha256": target_manifest["target_file_sha256"],
            "group_id": feature_manifest["group_id"],
            "configuration": config.model_dump(),
            "boundaries": boundaries.summary(),
            "label_cutoff": label_cutoff.isoformat(),
            "feature_row_count": len(row_origins),
            "feature_count": feature_manifest["feature_count"],
            "total_targets": expected_count,
            "decision_counts": {decision: decision_counts[decision] for decision in DECISIONS},
            "origin_partition_counts": {
                partition: origin_partition_counts[partition] for partition in PARTITIONS
            },
            "purge_reasons": dict(purge_reasons),
            "eligible_examples": sum(decision_counts[partition] for partition in PARTITIONS),
            "purged_examples": decision_counts["PURGED"],
            "unavailable_examples": unavailable_count,
            "target_group_count": len(groups),
            "groups": group_summaries,
            "split_file": split_path.name,
            "split_file_sha256": file_sha256(split_path),
            "split_file_bytes": split_path.stat().st_size,
            "source_metadata_verified": target_manifest.get(
                "source_metadata_verified",
                False,
            ),
            "landslide_event_labels_included": False,
            "model_training_authorized": False,
            "production_approval": False,
        }

        manifest_path = temporary_output / "split_manifest.json"

        manifest_path.write_text(
            json.dumps(
                output_manifest,
                indent=4,
                allow_nan=False,
            ),
            encoding="utf-8",
        )

        temporary_output.rename(output_directory)

    print(
        json.dumps(
            {key: value for key, value in output_manifest.items() if key != "groups"},
            indent=4,
        )
    )

    print(f"Environmental split dataset: {output_directory}")

    return output_directory


def main() -> None:
    """Run chronological environmental dataset splitting."""

    parser = argparse.ArgumentParser(
        description=("Create leakage-aware environmental research splits")
    )

    parser.add_argument(
        "--dataset-directory",
        required=True,
    )

    parser.add_argument(
        "--target-directory",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=None,
    )

    parser.add_argument(
        "--output-root",
        default="experiments/c3/research_runs",
    )

    args = parser.parse_args()

    config = load_environmental_split_config(args.config)

    split_environmental_dataset(
        dataset_directory=args.dataset_directory,
        target_directory=args.target_directory,
        output_root=args.output_root,
        config=config,
    )


if __name__ == "__main__":
    main()
