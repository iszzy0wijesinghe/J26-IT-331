"""Reproducible CSV dataset exports for GeoNex C3."""

import csv
import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.dataset_builder import (
    TrainingExample,
)
from components.c3_forecasting.dataset_splitter import (
    DatasetSplit,
)

EXPORT_VERSION = "1.0.0"


METADATA_COLUMNS = (
    "zone_id",
    "sensor_instance_id",
    "family",
    "canonical_unit",
    "source_origin",
    "forecast_origin",
    "target_at",
    "target_available_at",
    "target_stored_at",
    "target_value",
    "target_event_id",
    "input_event_ids",
    "dataset_version",
    "feature_version",
    "registry_version",
    "calibration_version",
    "cross_sensor_version",
)


def collect_feature_columns(
    examples: Iterable[TrainingExample],
) -> tuple[str, ...]:
    """Create a deterministic feature schema."""

    columns = set()

    for example in examples:
        columns.update(example.features.keys())

    reserved = set(METADATA_COLUMNS)

    collisions = columns & reserved

    if collisions:
        raise ValueError(f"Feature names collide with metadata: {sorted(collisions)}")

    return tuple(sorted(columns))


def sha256_file(
    path: Path,
) -> str:
    """Calculate the SHA-256 checksum of a file."""

    digest = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(
            lambda: file.read(65536),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def write_json(
    path: Path,
    data: dict,
) -> None:

    path.write_text(
        json.dumps(
            data,
            indent=4,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def example_to_row(
    example: TrainingExample,
    feature_columns: tuple[str, ...],
) -> dict:
    """Convert an example to one CSV record."""

    row = {
        "zone_id": example.zone_id,
        "sensor_instance_id": (example.sensor_instance_id),
        "family": example.family,
        "canonical_unit": (example.canonical_unit),
        "source_origin": (example.source_origin.value),
        "forecast_origin": (example.forecast_origin.isoformat()),
        "target_at": (example.target_at.isoformat()),
        "target_available_at": (example.target_available_at.isoformat()),
        "target_stored_at": (example.target_stored_at.isoformat()),
        "target_value": example.target_value,
        "target_event_id": example.target_event_id,
        "input_event_ids": json.dumps(example.input_event_ids),
        "dataset_version": (example.dataset_version),
        "feature_version": (example.feature_version),
        "registry_version": (example.registry_version),
        "calibration_version": (example.calibration_version),
        "cross_sensor_version": (example.cross_sensor_version),
    }

    for column in feature_columns:
        row[column] = example.features.get(column)

    return row


def write_partition_csv(
    path: Path,
    examples: tuple[TrainingExample, ...],
    feature_columns: tuple[str, ...],
) -> None:
    """Write examples using a consistent column schema."""

    fieldnames = METADATA_COLUMNS + feature_columns

    with path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fieldnames,
            extrasaction="raise",
        )

        writer.writeheader()

        for example in examples:
            writer.writerow(
                example_to_row(
                    example,
                    feature_columns,
                )
            )


class DatasetExporter:
    """Export split datasets and reproducibility metadata."""

    def export(
        self,
        split: DatasetSplit,
        output_directory: str | Path,
        *,
        data_purpose: str,
    ) -> Path:
        """Export a versioned dataset to a new directory."""

        if data_purpose not in {
            "DEVELOPMENT_TEST",
            "RESEARCH",
            "VALIDATED_FIELD",
        }:
            raise ValueError("Invalid dataset purpose")

        output_path = Path(output_directory)

        if output_path.exists() and any(output_path.iterdir()):
            raise FileExistsError("Dataset export directory must be empty")

        retained = split.train.examples + split.validation.examples + split.test.examples

        if not retained:
            raise ValueError("No retained examples to export")

        # Derive the model input schema exclusively
        # from the training partition.

        feature_columns = collect_feature_columns(split.train.examples)

        if not feature_columns:
            raise ValueError("Training feature schema is empty")

        known_features = set(feature_columns)

        for example in retained:
            unexpected = example.features.keys() - known_features

            if unexpected:
                raise ValueError(
                    "Evaluation example contains "
                    "features absent from the "
                    "training schema: "
                    f"{sorted(unexpected)}"
                )

        output_path.mkdir(
            parents=True,
            exist_ok=True,
        )

        files = {}

        partitions = (
            split.train,
            split.validation,
            split.test,
        )

        for partition in partitions:
            filename = f"{partition.name}.csv"

            path = output_path / filename

            write_partition_csv(
                path,
                partition.examples,
                feature_columns,
            )

            files[filename] = {
                "sha256": sha256_file(path),
                "examples": (partition.total_examples),
            }

        schema_path = output_path / "feature_schema.json"

        write_json(
            schema_path,
            {
                "export_version": EXPORT_VERSION,
                "feature_columns": list(feature_columns),
                "feature_count": len(feature_columns),
                "target_column": "target_value",
                "metadata_columns": list(METADATA_COLUMNS),
                "missing_value_representation": ("empty CSV field"),
                "schema_source": ("training partition only"),
            },
        )

        files[schema_path.name] = {"sha256": sha256_file(schema_path)}

        purge_path = output_path / "purged_examples.json"

        write_json(
            purge_path,
            {
                "total_purged": (split.total_purged),
                "purge_reasons": (split.purge_reasons),
                "examples": [
                    {
                        "zone_id": (example.zone_id),
                        "sensor_instance_id": (example.sensor_instance_id),
                        "forecast_origin": (example.forecast_origin.isoformat()),
                        "target_at": (example.target_at.isoformat()),
                        "target_stored_at": (example.target_stored_at.isoformat()),
                        "horizon_seconds": (example.horizon_seconds),
                        "target_event_id": (example.target_event_id),
                    }
                    for example in split.purged_examples
                ],
            },
        )

        files[purge_path.name] = {"sha256": sha256_file(purge_path)}

        manifest_path = output_path / "manifest.json"

        write_json(
            manifest_path,
            {
                "export_version": (EXPORT_VERSION),
                "exported_at": (datetime.now(UTC).isoformat()),
                "data_purpose": data_purpose,
                "feature_count": len(feature_columns),
                "split": split.summary(),
                "files": files,
                "production_approval": False,
            },
        )

        return manifest_path
