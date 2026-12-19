"""Load chronological environmental datasets for research forecasting."""

import argparse
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from components.c3_forecasting.environmental_dataset_splitter import (
    DECISIONS,
    PARTITIONS,
    assign_target,
    build_split_boundaries,
    load_feature_origins,
    parse_timestamp,
    read_json,
    read_jsonl,
    validate_checksum,
)
from components.c3_forecasting.environmental_split_config import (
    EnvironmentalSplitConfig,
)

LOADER_VERSION = "environmental-dataset-loader-1.0.0"


@dataclass(frozen=True, slots=True)
class EnvironmentalGroup:
    """Sensor and forecasting-horizon identity."""

    sensor_instance_id: str
    zone_id: str
    family: str
    canonical_unit: str
    horizon_seconds: int

    @property
    def key(self) -> tuple[str, int]:
        return (
            self.sensor_instance_id,
            self.horizon_seconds,
        )

    def summary(self) -> dict:
        return {
            "sensor_instance_id": self.sensor_instance_id,
            "zone_id": self.zone_id,
            "family": self.family,
            "canonical_unit": self.canonical_unit,
            "horizon_seconds": self.horizon_seconds,
        }


@dataclass(frozen=True, slots=True)
class EnvironmentalSample:
    """Reference to a feature row and its verified actual target."""

    row_index: int
    row_id: str
    forecast_origin: datetime
    target_at: datetime
    actual_available_at: datetime
    actual_observation_id: str
    target_value: float


@dataclass(frozen=True, slots=True)
class EnvironmentalPartition:
    """Model-ready data for one sensor, horizon and partition."""

    group: EnvironmentalGroup
    partition: str
    feature_names: tuple[str, ...]

    X: np.ndarray
    y: np.ndarray

    persistence_predictions: np.ndarray

    row_ids: tuple[str, ...]
    forecast_origins: tuple[datetime, ...]
    target_timestamps: tuple[datetime, ...]
    actual_available_timestamps: tuple[datetime, ...]
    actual_observation_ids: tuple[str, ...]

    @property
    def sample_count(self) -> int:
        return len(self.y)

    @property
    def feature_count(self) -> int:
        return len(self.feature_names)

    @property
    def persistence_available_count(self) -> int:
        return int(np.isfinite(self.persistence_predictions).sum())

    @property
    def persistence_coverage(self) -> float:
        if self.sample_count == 0:
            return 0.0

        return self.persistence_available_count / self.sample_count

    def summary(self) -> dict:
        """Return partition statistics without exposing labels."""

        return {
            **self.group.summary(),
            "partition": self.partition,
            "sample_count": self.sample_count,
            "feature_count": self.feature_count,
            "persistence_available_count": (self.persistence_available_count),
            "persistence_coverage": (self.persistence_coverage),
            "unique_actual_targets": len(set(self.actual_observation_ids)),
            "unique_forecast_origins": len(set(self.forecast_origins)),
        }


def extract_feature_names(
    feature_schema: list,
) -> tuple[str, ...]:
    """Extract ordered feature names from a supported schema."""

    if not isinstance(feature_schema, list):
        raise ValueError("Feature schema must be a list")

    names = []

    for item in feature_schema:
        if isinstance(item, str):
            name = item

        elif isinstance(item, dict):
            name = item.get(
                "name",
                item.get("feature_name"),
            )

            if "name" in item and "feature_name" in item and item["name"] != item["feature_name"]:
                raise ValueError("Conflicting feature schema names")

        else:
            raise ValueError("Unsupported feature schema entry")

        if not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid feature name")

        names.append(name)

    if not names:
        raise ValueError("Feature schema is empty")

    if len(set(names)) != len(names):
        raise ValueError("Duplicate feature names")

    return tuple(names)


def normalize_feature_value(
    value,
) -> float:
    """Preserve missing values and reject invalid feature data."""

    if value is None:
        return float("nan")

    if isinstance(value, bool):
        return float(value)

    if not isinstance(value, (int, float)):
        raise ValueError("Unsupported non-numeric feature value")

    numeric = float(value)

    if not math.isfinite(numeric):
        raise ValueError("Non-finite source feature value")

    return numeric


def load_feature_matrix(
    *,
    feature_path: Path,
    manifest: dict,
    row_origins: dict[str, datetime],
) -> tuple[np.ndarray, dict[str, int], tuple[str, ...]]:
    """Load one shared, ordered feature matrix."""

    feature_names = extract_feature_names(manifest["feature_schema"])

    if len(feature_names) != manifest["feature_count"]:
        raise ValueError("Feature schema dimension mismatch")

    matrix = np.empty(
        (
            len(row_origins),
            len(feature_names),
        ),
        dtype=np.float64,
    )

    row_indices = {}

    for index, record in enumerate(read_jsonl(feature_path)):
        if index >= len(row_origins):
            raise ValueError("Unexpected additional feature rows")

        row_id = record["row_id"]

        if row_id not in row_origins:
            raise ValueError("Unknown feature row identity")

        if row_id in row_indices:
            raise ValueError("Duplicate feature matrix row")

        if parse_timestamp(record["forecast_origin"]) != row_origins[row_id]:
            raise ValueError("Feature matrix origin mismatch")

        values = record["feature_values"]

        if len(values) != len(feature_names):
            raise ValueError("Feature vector dimensions mismatch")

        matrix[index] = [normalize_feature_value(value) for value in values]

        row_indices[row_id] = index

    if len(row_indices) != len(row_origins):
        raise ValueError("Incomplete feature matrix")

    matrix.setflags(write=False)

    return (
        matrix,
        row_indices,
        feature_names,
    )


def find_persistence_columns(
    feature_names: tuple[str, ...],
    group: EnvironmentalGroup,
) -> tuple[int, int]:
    """Identify the target sensor's current usable measurement."""

    prefix = f"sensor::{group.zone_id}::{group.sensor_instance_id}::"

    value_feature = prefix + "latest_value"
    usable_feature = prefix + "current_usable"

    try:
        value_index = feature_names.index(value_feature)

        usable_index = feature_names.index(usable_feature)

    except ValueError as error:
        raise ValueError(f"Persistence features missing for {group.sensor_instance_id}") from error

    return (
        value_index,
        usable_index,
    )


def build_persistence_predictions(
    X: np.ndarray,
    *,
    feature_names: tuple[str, ...],
    group: EnvironmentalGroup,
) -> np.ndarray:
    """Use only current usable sensor values for persistence."""

    value_index, usable_index = find_persistence_columns(
        feature_names,
        group,
    )

    latest_values = X[:, value_index]
    usable_flags = X[:, usable_index]

    eligible = np.isfinite(latest_values) & (usable_flags == 1.0)

    predictions = np.full(
        X.shape[0],
        np.nan,
        dtype=np.float64,
    )

    predictions[eligible] = latest_values[eligible]

    predictions.setflags(write=False)

    return predictions


class EnvironmentalDataset:
    """Shared feature matrix with grouped target references."""

    def __init__(
        self,
        *,
        matrix: np.ndarray,
        feature_names: tuple[str, ...],
        groups: dict,
        samples: dict,
        counts: dict,
        include_test: bool,
        parent_dataset_sha256: str,
        split_manifest_sha256: str,
        boundary_summary: dict,
    ) -> None:

        self._matrix = matrix
        self._feature_names = feature_names
        self._groups = groups
        self._samples = samples
        self._counts = counts
        self._include_test = include_test

        self.parent_dataset_sha256 = parent_dataset_sha256

        self.split_manifest_sha256 = split_manifest_sha256

        self.boundary_summary = boundary_summary

    @property
    def feature_names(self) -> tuple[str, ...]:
        return self._feature_names

    @property
    def feature_count(self) -> int:
        return len(self._feature_names)

    @property
    def feature_row_count(self) -> int:
        return self._matrix.shape[0]

    @property
    def feature_matrix_bytes(self) -> int:
        return self._matrix.nbytes

    @property
    def groups(self) -> tuple[EnvironmentalGroup, ...]:
        return tuple(self._groups[key] for key in sorted(self._groups))

    @property
    def group_count(self) -> int:
        return len(self._groups)

    @property
    def test_access_enabled(self) -> bool:
        return self._include_test

    def get_partition(
        self,
        *,
        sensor_instance_id: str,
        horizon_seconds: int,
        partition: str,
    ) -> EnvironmentalPartition:
        """Materialize only the requested sensor-horizon partition."""

        if partition not in PARTITIONS:
            raise ValueError(f"Unsupported partition: {partition}")

        if partition == "TEST" and not self._include_test:
            raise PermissionError("Independent test access is disabled")

        key = (
            sensor_instance_id,
            horizon_seconds,
        )

        if key not in self._groups:
            raise KeyError(f"Unknown environmental group: {key}")

        group = self._groups[key]

        samples = sorted(
            self._samples.get(
                (key, partition),
                (),
            ),
            key=lambda sample: sample.forecast_origin,
        )

        indices = np.asarray(
            [sample.row_index for sample in samples],
            dtype=np.intp,
        )

        X = self._matrix[indices]

        y = np.asarray(
            [sample.target_value for sample in samples],
            dtype=np.float64,
        )

        X.setflags(write=False)
        y.setflags(write=False)

        persistence_predictions = build_persistence_predictions(
            X,
            feature_names=self._feature_names,
            group=group,
        )

        return EnvironmentalPartition(
            group=group,
            partition=partition,
            feature_names=self._feature_names,
            X=X,
            y=y,
            persistence_predictions=(persistence_predictions),
            row_ids=tuple(sample.row_id for sample in samples),
            forecast_origins=tuple(sample.forecast_origin for sample in samples),
            target_timestamps=tuple(sample.target_at for sample in samples),
            actual_available_timestamps=tuple(sample.actual_available_at for sample in samples),
            actual_observation_ids=tuple(sample.actual_observation_id for sample in samples),
        )

    def summary(self) -> dict:
        """Report loaded dataset structure and partition sizes."""

        group_summaries = []

        loaded_partitions = PARTITIONS if self._include_test else ("TRAINING", "VALIDATION")

        for group in self.groups:
            counts = self._counts[group.key]

            group_summaries.append(
                {
                    **group.summary(),
                    "training_examples": counts["TRAINING"],
                    "validation_examples": counts["VALIDATION"],
                    "test_examples": counts["TEST"],
                    "purged_examples": counts["PURGED"],
                    "unavailable_examples": counts["UNAVAILABLE"],
                }
            )

        total_counts = Counter()

        for counts in self._counts.values():
            total_counts.update(counts)

        return {
            "loader_version": LOADER_VERSION,
            "data_purpose": "RESEARCH",
            "feature_row_count": self.feature_row_count,
            "feature_count": self.feature_count,
            "feature_matrix_bytes": self.feature_matrix_bytes,
            "target_group_count": self.group_count,
            "parent_dataset_sha256": (self.parent_dataset_sha256),
            "split_manifest_sha256": (self.split_manifest_sha256),
            "boundaries": self.boundary_summary,
            "loaded_partitions": list(loaded_partitions),
            "test_access_enabled": (self.test_access_enabled),
            "decision_counts": {decision: total_counts[decision] for decision in DECISIONS},
            "loaded_examples": sum(total_counts[partition] for partition in loaded_partitions),
            "groups": group_summaries,
            "landslide_model_training_authorized": False,
            "model_training_authorized": False,
            "production_approval": False,
        }


def validate_loader_manifests(
    feature_manifest: dict,
    split_manifest: dict,
) -> None:
    """Verify that split and feature artifacts are compatible."""

    for manifest in (
        feature_manifest,
        split_manifest,
    ):
        if manifest.get("status") != "COMPLETED":
            raise ValueError("Incomplete dataset artifact")

        if manifest.get("data_purpose") != "RESEARCH":
            raise ValueError("Only research datasets are supported")

    if feature_manifest["dataset_sha256"] != split_manifest["parent_dataset_sha256"]:
        raise ValueError("Environmental dataset identity mismatch")

    if feature_manifest["group_id"] != split_manifest["group_id"]:
        raise ValueError("Environmental group mismatch")

    if (
        feature_manifest["row_count"] != split_manifest["feature_row_count"]
        or feature_manifest["feature_count"] != split_manifest["feature_count"]
    ):
        raise ValueError("Feature dataset dimensions mismatch")

    if feature_manifest.get("future_targets_included") is not False:
        raise ValueError("Feature data contains future targets")

    if feature_manifest.get("landslide_labels_included") is not False:
        raise ValueError("Unexpected feature dataset landslide labels")

    if split_manifest.get("landslide_event_labels_included") is not False:
        raise ValueError("Unexpected split dataset landslide labels")


def load_environmental_dataset(
    *,
    dataset_directory: str | Path,
    split_directory: str | Path,
    include_test: bool = False,
) -> EnvironmentalDataset:
    """Load and verify the environmental research dataset."""

    if type(include_test) is not bool:
        raise ValueError("include_test must be a boolean")

    dataset_directory = Path(dataset_directory)
    split_directory = Path(split_directory)

    feature_manifest_path = dataset_directory / "dataset_manifest.json"

    split_manifest_path = split_directory / "split_manifest.json"

    feature_manifest = read_json(feature_manifest_path)

    split_manifest = read_json(split_manifest_path)

    validate_loader_manifests(
        feature_manifest,
        split_manifest,
    )

    validate_checksum(
        feature_manifest_path,
        split_manifest["feature_manifest_sha256"],
    )

    if feature_manifest["feature_file"] != "feature_rows.jsonl.gz":
        raise ValueError("Unexpected feature filename")

    if split_manifest["split_file"] != "split_targets.jsonl.gz":
        raise ValueError("Unexpected split filename")

    feature_path = dataset_directory / feature_manifest["feature_file"]

    split_path = split_directory / split_manifest["split_file"]

    feature_file_info = feature_manifest["files"][feature_manifest["feature_file"]]

    feature_checksum = (
        feature_file_info["sha256"] if isinstance(feature_file_info, dict) else feature_file_info
    )

    if feature_checksum != split_manifest["parent_feature_file_sha256"]:
        raise ValueError("Parent feature checksum identity mismatch")

    validate_checksum(
        feature_path,
        feature_checksum,
    )

    validate_checksum(
        split_path,
        split_manifest["split_file_sha256"],
    )

    row_origins = load_feature_origins(
        feature_path,
        manifest=feature_manifest,
    )

    matrix, row_indices, feature_names = load_feature_matrix(
        feature_path=feature_path,
        manifest=feature_manifest,
        row_origins=row_origins,
    )

    config = EnvironmentalSplitConfig(**split_manifest["configuration"])

    boundaries = build_split_boundaries(
        list(row_origins.values()),
        config,
    )

    if boundaries.summary() != split_manifest["boundaries"]:
        raise ValueError("Chronological split boundary mismatch")

    label_cutoff = parse_timestamp(split_manifest["label_cutoff"])

    expected_groups = {
        (
            record["sensor_instance_id"],
            record["horizon_seconds"],
        ): record
        for record in split_manifest["groups"]
    }

    if len(expected_groups) != split_manifest["target_group_count"] or len(expected_groups) != len(
        split_manifest["groups"]
    ):
        raise ValueError("Duplicate or incomplete target group manifest")

    groups = {}
    seen = set()
    samples = defaultdict(list)
    counts = defaultdict(Counter)
    used_actuals = {}

    for target in read_jsonl(split_path):
        row_id = target["row_id"]

        if row_id not in row_indices:
            raise ValueError("Split target references unknown feature row")

        if target["group_id"] != feature_manifest["group_id"]:
            raise ValueError("Target research group mismatch")

        origin = parse_timestamp(target["forecast_origin"])

        if origin != row_origins[row_id]:
            raise ValueError("Split target origin mismatch")

        group = EnvironmentalGroup(
            sensor_instance_id=target["sensor_instance_id"],
            zone_id=target["zone_id"],
            family=target["family"],
            canonical_unit=target["canonical_unit"],
            horizon_seconds=target["horizon_seconds"],
        )

        key = group.key

        if key not in expected_groups:
            raise ValueError("Unexpected environmental target group")

        if key in groups and groups[key] != group:
            raise ValueError("Conflicting environmental group metadata")

        if key not in groups:
            find_persistence_columns(
                feature_names,
                group,
            )

            groups[key] = group

        identity = (
            row_id,
            key,
        )

        if identity in seen:
            raise ValueError("Duplicate split target")

        seen.add(identity)

        verified = assign_target(
            target,
            boundaries=boundaries,
            label_cutoff=label_cutoff,
        )

        if (
            target["split_decision"] != verified.decision
            or target["split_reason"] != verified.reason
            or target["origin_partition"] != verified.origin_partition
        ):
            raise ValueError("Stored split decision failed verification")

        decision = verified.decision

        counts[key][decision] += 1

        if decision not in PARTITIONS:
            continue

        actual_identity = (
            group.sensor_instance_id,
            target["actual_observation_id"],
        )

        previous_partition = used_actuals.get(actual_identity)

        if previous_partition is not None and previous_partition != decision:
            raise ValueError("Actual observation crosses partitions")

        used_actuals[actual_identity] = decision

        if decision == "TEST" and not include_test:
            continue

        samples[(key, decision)].append(
            EnvironmentalSample(
                row_index=row_indices[row_id],
                row_id=row_id,
                forecast_origin=origin,
                target_at=parse_timestamp(target["target_at"]),
                actual_available_at=parse_timestamp(target["actual_assumed_available_at"]),
                actual_observation_id=target["actual_observation_id"],
                target_value=float(target["actual_value"]),
            )
        )

        if len(samples[(key, decision)]) > len(row_origins):
            raise ValueError("Unexpected partition size")

    expected_target_count = len(row_origins) * len(expected_groups)

    if len(seen) != split_manifest["total_targets"] or len(seen) != expected_target_count:
        raise ValueError("Incomplete split target matrix")

    if set(groups) != set(expected_groups):
        raise ValueError("Environmental target groups are incomplete")

    total_counts = Counter()

    report_fields = {
        "TRAINING": "training_examples",
        "VALIDATION": "validation_examples",
        "TEST": "test_examples",
        "PURGED": "purged_examples",
        "UNAVAILABLE": "unavailable_examples",
    }

    for key, group_counts in counts.items():
        expected = expected_groups[key]

        for decision, field in report_fields.items():
            if group_counts[decision] != expected[field]:
                raise ValueError(f"Target group count mismatch: {key}, {decision}")

        total_counts.update(group_counts)

    for decision in DECISIONS:
        if total_counts[decision] != split_manifest["decision_counts"][decision]:
            raise ValueError(f"Total split count mismatch: {decision}")

    return EnvironmentalDataset(
        matrix=matrix,
        feature_names=feature_names,
        groups=groups,
        samples=samples,
        counts=counts,
        include_test=include_test,
        parent_dataset_sha256=feature_manifest["dataset_sha256"],
        split_manifest_sha256=(split_manifest_checksum(split_manifest_path)),
        boundary_summary=boundaries.summary(),
    )


def split_manifest_checksum(
    path: Path,
) -> str:
    """Calculate the split manifest identity."""

    from components.c3_forecasting.environmental_dataset_splitter import (
        file_sha256,
    )

    return file_sha256(path)


def main() -> None:
    """Inspect loaded environmental research data."""

    parser = argparse.ArgumentParser(
        description=("Validate and load environmental forecasting datasets")
    )

    parser.add_argument(
        "--dataset-directory",
        required=True,
    )

    parser.add_argument(
        "--split-directory",
        required=True,
    )

    parser.add_argument(
        "--output",
        default=None,
    )

    args = parser.parse_args()

    dataset = load_environmental_dataset(
        dataset_directory=args.dataset_directory,
        split_directory=args.split_directory,
        include_test=False,
    )

    report = dataset.summary()

    partition_summaries = []

    for group in dataset.groups:
        for partition_name in (
            "TRAINING",
            "VALIDATION",
        ):
            partition = dataset.get_partition(
                sensor_instance_id=group.sensor_instance_id,
                horizon_seconds=group.horizon_seconds,
                partition=partition_name,
            )

            partition_summaries.append(partition.summary())

    report["partition_summaries"] = partition_summaries

    if args.output is not None:
        output_path = Path(args.output)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        output_path.write_text(
            json.dumps(
                report,
                indent=4,
                allow_nan=False,
            ),
            encoding="utf-8",
        )

    print(
        json.dumps(
            {
                key: value
                for key, value in report.items()
                if key
                not in (
                    "groups",
                    "partition_summaries",
                )
            },
            indent=4,
        )
    )


if __name__ == "__main__":
    main()
