"""Verified dataset loading for GeoNex C3."""

import csv
import hmac
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from components.c3_forecasting.dataset_builder import (
    TrainingExample,
)
from components.c3_forecasting.dataset_exporter import (
    EXPORT_VERSION,
    METADATA_COLUMNS,
    sha256_file,
)
from components.c3_forecasting.dataset_splitter import (
    DatasetPartition,
    DatasetSplit,
    validate_training_example,
)
from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from shared.enums import SourceOrigin

DATASET_LOADER_VERSION = "1.0.0"


class DatasetIntegrityError(ValueError):
    """Dataset integrity or consistency failure."""


REQUIRED_FILES = {
    "train.csv",
    "validation.csv",
    "test.csv",
    "feature_schema.json",
    "purged_examples.json",
}


@dataclass(frozen=True, slots=True)
class LoadedDataset:
    """Verified dataset and retained training partitions."""

    directory: Path

    manifest_sha256: str

    data_purpose: str

    feature_columns: tuple[str, ...]

    split: DatasetSplit

    original_example_count: int

    original_purged_count: int

    purge_audit: dict

    manifest: dict

    loader_version: str = DATASET_LOADER_VERSION

    def summary(self) -> dict:

        return {
            "loader_version": self.loader_version,
            "directory": str(self.directory),
            "manifest_sha256": self.manifest_sha256,
            "data_purpose": self.data_purpose,
            "source_origin": (self.split.source_origin.value),
            "feature_count": len(self.feature_columns),
            "training_examples": (self.split.train.total_examples),
            "validation_examples": (self.split.validation.total_examples),
            "test_examples": (self.split.test.total_examples),
            "retained_examples": (self.split.total_retained),
            "original_examples": (self.original_example_count),
            "original_purged_examples": (self.original_purged_count),
            "production_approval": False,
        }


def read_json(path: Path) -> dict:
    """Read a JSON object."""

    with path.open(
        "r",
        encoding="utf-8",
    ) as file:
        data = json.load(file)

    if not isinstance(data, dict):
        raise DatasetIntegrityError(f"Expected JSON object: {path.name}")

    return data


def parse_timestamp(value: str) -> datetime:
    """Parse a timezone-aware ISO timestamp."""

    timestamp = datetime.fromisoformat(value)

    return validate_timestamp(
        timestamp,
        "dataset_timestamp",
    )


def parse_feature(
    value: str,
) -> float | None:
    """Preserve missing values and reject invalid numbers."""

    if value == "":
        return None

    number = float(value)

    if not math.isfinite(number):
        raise DatasetIntegrityError("Non-finite numerical feature")

    return number


def parse_event_ids(value: str) -> tuple[str, ...]:
    """Restore evidence identifiers."""

    identifiers = json.loads(value)

    if not isinstance(identifiers, list):
        raise DatasetIntegrityError("Input event identifiers must be a list")

    if any(not isinstance(item, str) or not item.strip() for item in identifiers):
        raise DatasetIntegrityError("Invalid input event identifier")

    if len(set(identifiers)) != len(identifiers):
        raise DatasetIntegrityError("Duplicate input evidence identifiers")

    return tuple(identifiers)


class DatasetLoader:
    """Verify and restore exported C3 datasets."""

    def __init__(
        self,
        maximum_rows_per_partition: int = 100_000,
    ) -> None:

        if maximum_rows_per_partition <= 0:
            raise ValueError("Maximum row count must be positive")

        self.maximum_rows_per_partition = maximum_rows_per_partition

    @staticmethod
    def _check_file(path: Path) -> None:

        if path.is_symlink():
            raise DatasetIntegrityError(f"Symbolic links are unsupported: {path.name}")

        if not path.is_file():
            raise DatasetIntegrityError(f"Required file missing: {path.name}")

    @staticmethod
    def _check_digest(
        actual: str,
        expected: str,
        filename: str,
    ) -> None:

        if not isinstance(expected, str) or not re.fullmatch(
            r"[0-9a-f]{64}",
            expected,
        ):
            raise DatasetIntegrityError(f"Invalid checksum: {filename}")

        if not hmac.compare_digest(
            actual,
            expected,
        ):
            raise DatasetIntegrityError(f"Checksum mismatch: {filename}")

    def _verify_manifest(
        self,
        directory: Path,
        expected_manifest_sha256: str,
    ) -> dict:

        if directory.is_symlink():
            raise DatasetIntegrityError("Dataset directory cannot be a symbolic link")

        manifest_path = directory / "manifest.json"

        self._check_file(manifest_path)

        self._check_digest(
            sha256_file(manifest_path),
            expected_manifest_sha256,
            manifest_path.name,
        )

        manifest = read_json(manifest_path)

        if manifest.get("export_version") != EXPORT_VERSION:
            raise DatasetIntegrityError("Unsupported dataset export version")

        if manifest.get("production_approval") is not False:
            raise DatasetIntegrityError("Unexpected dataset approval status")

        if manifest.get("data_purpose") not in {
            "DEVELOPMENT_TEST",
            "RESEARCH",
            "VALIDATED_FIELD",
        }:
            raise DatasetIntegrityError("Invalid dataset purpose")

        files = manifest.get("files")

        if not isinstance(files, dict) or set(files) != REQUIRED_FILES:
            raise DatasetIntegrityError("Unexpected dataset file manifest")

        for filename in sorted(REQUIRED_FILES):
            path = directory / filename

            self._check_file(path)

            self._check_digest(
                sha256_file(path),
                files[filename]["sha256"],
                filename,
            )

        return manifest

    @staticmethod
    def _load_schema(
        directory: Path,
        manifest: dict,
    ) -> tuple[str, ...]:

        schema = read_json(directory / "feature_schema.json")

        if schema.get("export_version") != EXPORT_VERSION:
            raise DatasetIntegrityError("Feature schema version mismatch")

        if schema.get("target_column") != "target_value":
            raise DatasetIntegrityError("Unexpected target column")

        if schema.get("metadata_columns") != list(METADATA_COLUMNS):
            raise DatasetIntegrityError("Dataset metadata schema mismatch")

        if schema.get("schema_source") != "training partition only":
            raise DatasetIntegrityError("Feature schema must originate from training")

        if schema.get("missing_value_representation") != "empty CSV field":
            raise DatasetIntegrityError("Unsupported missing value representation")

        columns = schema.get("feature_columns")

        if not isinstance(columns, list) or not columns:
            raise DatasetIntegrityError("Feature schema is empty or invalid")

        if any(not isinstance(name, str) or not name.strip() for name in columns):
            raise DatasetIntegrityError("Invalid feature column name")

        if len(set(columns)) != len(columns):
            raise DatasetIntegrityError("Duplicate feature columns")

        if set(columns) & set(METADATA_COLUMNS):
            raise DatasetIntegrityError("Feature and metadata columns collide")

        if "horizon_seconds" not in columns:
            raise DatasetIntegrityError("Prediction horizon feature is missing")

        for name in columns:
            if name != "horizon_seconds" and not name.startswith(
                (
                    "sensor__",
                    "context__",
                    "reporting__",
                )
            ):
                raise DatasetIntegrityError(f"Unexpected feature: {name}")

        if schema.get("feature_count") != len(columns) or manifest.get("feature_count") != len(
            columns
        ):
            raise DatasetIntegrityError("Feature count mismatch")

        return tuple(columns)

    @staticmethod
    def _parse_example(
        row: dict,
        feature_columns: tuple[str, ...],
        label_cutoff: datetime,
    ) -> TrainingExample:

        features = {name: parse_feature(row[name]) for name in feature_columns}

        horizon = features.get("horizon_seconds")

        if horizon is None or horizon <= 0 or not horizon.is_integer():
            raise DatasetIntegrityError("Invalid prediction horizon")

        horizon_seconds = int(horizon)

        features["horizon_seconds"] = horizon_seconds

        for name in (
            "zone_id",
            "sensor_instance_id",
            "family",
            "canonical_unit",
            "target_event_id",
            "dataset_version",
            "feature_version",
            "registry_version",
            "calibration_version",
        ):
            if not row[name].strip():
                raise DatasetIntegrityError(f"Required metadata missing: {name}")

        example = TrainingExample(
            zone_id=row["zone_id"],
            sensor_instance_id=(row["sensor_instance_id"]),
            family=row["family"],
            canonical_unit=row["canonical_unit"],
            source_origin=SourceOrigin(row["source_origin"]),
            forecast_origin=parse_timestamp(row["forecast_origin"]),
            target_at=parse_timestamp(row["target_at"]),
            target_available_at=parse_timestamp(row["target_available_at"]),
            target_stored_at=parse_timestamp(row["target_stored_at"]),
            horizon_seconds=horizon_seconds,
            features=features,
            target_value=float(row["target_value"]),
            input_event_ids=parse_event_ids(row["input_event_ids"]),
            target_event_id=(row["target_event_id"]),
            dataset_version=(row["dataset_version"]),
            feature_version=(row["feature_version"]),
            registry_version=(row["registry_version"]),
            calibration_version=(row["calibration_version"]),
            cross_sensor_version=(row["cross_sensor_version"] or None),
        )

        validate_training_example(
            example,
            label_cutoff,
        )

        return example

    def _load_partition(
        self,
        directory: Path,
        name: str,
        feature_columns: tuple[str, ...],
        manifest: dict,
        label_cutoff: datetime,
    ) -> DatasetPartition:

        filename = f"{name}.csv"

        expected_count = manifest["files"][filename]["examples"]

        if (
            type(expected_count) is not int
            or expected_count < 0
            or expected_count > self.maximum_rows_per_partition
        ):
            raise DatasetIntegrityError("Invalid partition row count")

        expected_headers = METADATA_COLUMNS + feature_columns

        examples = []

        with (directory / filename).open(
            "r",
            encoding="utf-8",
            newline="",
        ) as file:
            reader = csv.DictReader(file)

            if tuple(reader.fieldnames or ()) != expected_headers:
                raise DatasetIntegrityError(f"CSV header mismatch: {filename}")

            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    raise DatasetIntegrityError(f"Malformed CSV row: {filename}")

                if len(examples) >= self.maximum_rows_per_partition:
                    raise DatasetIntegrityError("Partition row limit exceeded")

                examples.append(
                    self._parse_example(
                        row,
                        feature_columns,
                        label_cutoff,
                    )
                )

        if len(examples) != expected_count:
            raise DatasetIntegrityError(f"CSV row count mismatch: {filename}")

        return DatasetPartition(
            name=name,
            examples=tuple(examples),
        )

    @staticmethod
    def _validate_partitions(
        split: DatasetSplit,
    ) -> None:

        if split.embargo_seconds < 0:
            raise DatasetIntegrityError("Invalid embargo duration")

        if not (split.validation_start < split.test_start <= split.label_cutoff):
            raise DatasetIntegrityError("Invalid partition boundaries")

        embargo = timedelta(seconds=split.embargo_seconds)

        train_boundary = split.validation_start - embargo

        validation_boundary = split.test_start - embargo

        seen = set()

        for partition in (
            split.train,
            split.validation,
            split.test,
        ):
            if not partition.examples:
                raise DatasetIntegrityError(f"Empty partition: {partition.name}")

            for example in partition.examples:
                if (
                    example.source_origin != split.source_origin
                    or example.dataset_version != split.dataset_version
                ):
                    raise DatasetIntegrityError("Incompatible dataset metadata")

                key = (
                    example.zone_id,
                    example.sensor_instance_id,
                    example.forecast_origin,
                    example.horizon_seconds,
                )

                if key in seen:
                    raise DatasetIntegrityError("Duplicate training example")

                seen.add(key)

                origin = example.forecast_origin

                stored = example.target_stored_at

                if partition.name == "train":
                    if origin >= train_boundary or stored >= train_boundary:
                        raise DatasetIntegrityError("Training boundary leakage")

                elif partition.name == "validation":
                    if (
                        origin < split.validation_start
                        or origin >= validation_boundary
                        or stored >= validation_boundary
                    ):
                        raise DatasetIntegrityError("Validation boundary leakage")

                elif partition.name == "test":
                    if origin < split.test_start:
                        raise DatasetIntegrityError("Invalid test forecast origin")

    def load(
        self,
        directory: str | Path,
        *,
        expected_manifest_sha256: str,
    ) -> LoadedDataset:
        """Restore and validate an exported dataset."""

        directory = Path(directory)

        manifest = self._verify_manifest(
            directory,
            expected_manifest_sha256,
        )

        feature_columns = self._load_schema(
            directory,
            manifest,
        )

        summary = manifest["split"]

        label_cutoff = parse_timestamp(summary["label_cutoff"])

        partitions = {
            name: self._load_partition(
                directory,
                name,
                feature_columns,
                manifest,
                label_cutoff,
            )
            for name in (
                "train",
                "validation",
                "test",
            )
        }

        retained_count = sum(partition.total_examples for partition in partitions.values())

        purge_audit = read_json(directory / "purged_examples.json")

        original_count = summary["original_examples"]

        purged_count = summary["purged_examples"]

        if (
            type(original_count) is not int
            or type(purged_count) is not int
            or purged_count < 0
            or retained_count != summary["retained_examples"]
            or original_count != retained_count + purged_count
            or purged_count != purge_audit["total_purged"]
            or purged_count != len(purge_audit["examples"])
            or summary["purge_reasons"] != purge_audit["purge_reasons"]
        ):
            raise DatasetIntegrityError("Dataset example accounting mismatch")

        for name, partition in partitions.items():
            if (
                partition.total_examples != summary[name]["total_examples"]
                or partition.unique_origins != summary[name]["unique_origins"]
            ):
                raise DatasetIntegrityError(f"Partition summary mismatch: {name}")

        # Exported purge records contain audit metadata,
        # not the full original TrainingExample objects.
        # The restored split therefore represents the
        # retained examples only.

        split = DatasetSplit(
            split_version=summary["split_version"],
            dataset_version=summary["dataset_version"],
            source_origin=SourceOrigin(summary["source_origin"]),
            label_cutoff=label_cutoff,
            validation_start=parse_timestamp(summary["validation_start"]),
            test_start=parse_timestamp(summary["test_start"]),
            embargo_seconds=summary["embargo_seconds"],
            original_example_count=retained_count,
            train=partitions["train"],
            validation=partitions["validation"],
            test=partitions["test"],
            purged_examples=(),
            purge_reasons={},
        )

        self._validate_partitions(split)

        return LoadedDataset(
            directory=directory,
            manifest_sha256=(expected_manifest_sha256),
            data_purpose=manifest["data_purpose"],
            feature_columns=feature_columns,
            split=split,
            original_example_count=original_count,
            original_purged_count=purged_count,
            purge_audit=purge_audit,
            manifest=manifest,
        )
