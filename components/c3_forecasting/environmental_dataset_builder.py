"""Chronological multivariate research dataset generation for GeoNex C3."""

import argparse
import gzip
import hashlib
import json
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from components.c3_forecasting.environmental_coverage import (
    load_environment_from_report,
    normalize_timestamp,
    validate_positive_integer,
)
from components.c3_forecasting.environmental_feature_builder import (
    EnvironmentalFeatureBuilder,
    validate_numeric_feature,
)
from components.c3_forecasting.environmental_spatial_config import (
    HH_SITE_GROUP_ID,
    load_spatial_config,
)
from components.c3_forecasting.hollin_hill_environment import (
    HollinHillEnvironmentalData,
)

DATASET_VERSION = "environmental-dataset-1.0.0"

DEFAULT_MAXIMUM_ORIGINS = 10000

DEFAULT_MAXIMUM_EVIDENCE_REFERENCES = 30000000

FEATURE_FILENAME = "feature_rows.jsonl.gz"

PROVENANCE_FILENAME = "row_provenance.jsonl.gz"

EVIDENCE_FILENAME = "evidence_catalog.jsonl.gz"

MANIFEST_FILENAME = "dataset_manifest.json"


def canonical_json(value) -> str:

    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def object_sha256(value) -> str:

    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def file_sha256(
    path: str | Path,
) -> str:

    digest = hashlib.sha256()

    with Path(path).open("rb") as file:
        for chunk in iter(
            lambda: file.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def generate_dataset_origins(
    *,
    start: datetime,
    end: datetime,
    stride_seconds: int,
    maximum_origins: int = DEFAULT_MAXIMUM_ORIGINS,
) -> tuple[datetime, ...]:
    """Generate predictable chronological origins; end is exclusive."""

    start = normalize_timestamp(start)

    end = normalize_timestamp(end)

    validate_positive_integer(
        stride_seconds,
        "Origin stride",
    )

    validate_positive_integer(
        maximum_origins,
        "Maximum origins",
    )

    if end <= start:
        raise ValueError("Dataset end must be after start")

    step = timedelta(seconds=stride_seconds)

    quotient, remainder = divmod(
        end - start,
        step,
    )

    count = quotient + int(remainder != timedelta(0))

    if count > maximum_origins:
        raise ValueError("Dataset origin budget exceeded")

    return tuple(start + index * step for index in range(count))


def write_json(
    path: Path,
    content: dict,
) -> None:

    path.write_text(
        json.dumps(
            content,
            indent=4,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def write_json_line(
    file,
    content,
) -> None:

    file.write(canonical_json(content) + "\n")


def row_configuration_identity(
    row: dict,
) -> dict:

    return {
        "environmental_feature_version": row["environmental_feature_version"],
        "group_id": row["group_id"],
        "scope": row["scope"],
        "target_zone_id": row["target_zone_id"],
        "registry_version": row["registry_version"],
        "registry_sha256": row["registry_sha256"],
        "spatial_config_sha256": row["spatial_config_sha256"],
        "feature_config_sha256": row["feature_config_sha256"],
        "replay_policy_sha256": row["replay_policy_sha256"],
        "maximum_age_intervals": row["maximum_age_intervals"],
    }


def validate_feature_row(
    row: dict,
    *,
    expected_group_id: str,
    expected_origin: datetime,
    expected_schema: tuple[str, ...] | None = None,
    expected_identity: dict | None = None,
) -> tuple[str, ...]:
    """Validate row integrity and keep schemas consistent."""

    if row["group_id"] != expected_group_id:
        raise ValueError("Environmental dataset group mismatch")

    row_origin = normalize_timestamp(datetime.fromisoformat(row["forecast_origin"]))

    if row_origin != expected_origin:
        raise ValueError("Environmental dataset forecast origin mismatch")

    if row["source_origin"] != "EXTERNAL":
        raise ValueError("External research evidence required")

    if row["assessment_context"] != "RETROSPECTIVE":
        raise ValueError("Retrospective environmental row required")

    if row["data_purpose"] != "RESEARCH":
        raise ValueError("Research-only environmental row required")

    for field in (
        "future_target_used",
        "model_training_authorized",
        "production_approval",
    ):
        if row.get(field) is not False:
            raise ValueError(f"Unexpected environmental row approval: {field}")

    schema = tuple(row["feature_schema"])

    if not schema:
        raise ValueError("Environmental feature schema cannot be empty")

    if len(set(schema)) != len(schema):
        raise ValueError("Duplicate environmental feature names")

    if schema != tuple(sorted(row["features"])):
        raise ValueError("Environmental feature schema mismatch")

    if row["feature_count"] != len(schema):
        raise ValueError("Environmental feature count mismatch")

    if expected_schema is not None:
        if schema != expected_schema:
            raise ValueError("Environmental dataset schema changed")

    identity = row_configuration_identity(row)

    if expected_identity is not None:
        if identity != expected_identity:
            raise ValueError("Environmental dataset configuration changed")

    event_ids = row["input_event_ids"]

    if not isinstance(event_ids, list):
        raise ValueError("Invalid input evidence references")

    if any(not isinstance(event_id, str) or not event_id.strip() for event_id in event_ids):
        raise ValueError("Invalid input evidence identity")

    if len(set(event_ids)) != len(event_ids):
        raise ValueError("Duplicate input evidence identity")

    if len(event_ids) != row["input_event_count"]:
        raise ValueError("Input evidence count mismatch")

    sensor_count = row["sensor_count"]

    usable = row["usable_sensor_count"]

    stale = row["stale_sensor_count"]

    missing = row["missing_sensor_count"]

    degraded = row["degraded_sensor_count"]

    validate_positive_integer(
        sensor_count,
        "Sensor count",
    )

    for count in (
        usable,
        stale,
        missing,
        degraded,
    ):
        if type(count) is not int or count < 0:
            raise ValueError("Invalid environmental sensor count")

    if usable + stale + missing + degraded != sensor_count:
        raise ValueError("Environmental sensor status count mismatch")

    for value in row["features"].values():
        validate_numeric_feature(value)

    return schema


def generate_row_identity(
    row: dict,
    source_file_sha256: dict,
) -> str:

    return object_sha256(
        {
            "configuration": row_configuration_identity(row),
            "forecast_origin": row["forecast_origin"],
            "history_start": row["history_start"],
            "features": row["features"],
            "input_event_ids": sorted(row["input_event_ids"]),
            "sensor_count": row["sensor_count"],
            "usable_sensor_count": row["usable_sensor_count"],
            "stale_sensor_count": row["stale_sensor_count"],
            "missing_sensor_count": row["missing_sensor_count"],
            "degraded_sensor_count": row["degraded_sensor_count"],
            "source_file_sha256": source_file_sha256,
        }
    )


def export_environmental_dataset(
    *,
    environment: HollinHillEnvironmentalData,
    builder: EnvironmentalFeatureBuilder,
    group_id: str,
    start: datetime,
    end: datetime,
    stride_seconds: int,
    output_directory: str | Path,
    maximum_origins: int = DEFAULT_MAXIMUM_ORIGINS,
    maximum_evidence_references: int = (DEFAULT_MAXIMUM_EVIDENCE_REFERENCES),
) -> dict:
    """Stream research feature rows and normalized evidence references."""

    validate_positive_integer(
        maximum_evidence_references,
        "Maximum evidence references",
    )

    origins = generate_dataset_origins(
        start=start,
        end=end,
        stride_seconds=stride_seconds,
        maximum_origins=maximum_origins,
    )

    group = builder.get_group(group_id)

    zone_ids = sorted({member.zone_id for member in group.members})

    source_hashes = environment.metadata["source_file_sha256"]

    if builder.engineer.registry_sha256 != builder.resolution["registry_sha256"]:
        raise ValueError("Environmental builder registry identity mismatch")

    output_directory = Path(output_directory)

    if output_directory.exists():
        raise FileExistsError(f"Dataset directory already exists: {output_directory}")

    output_directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    manifest_path = output_directory / MANIFEST_FILENAME

    feature_path = output_directory / FEATURE_FILENAME

    provenance_path = output_directory / PROVENANCE_FILENAME

    evidence_path = output_directory / EVIDENCE_FILENAME

    started = time.perf_counter()

    manifest = {
        "dataset_version": DATASET_VERSION,
        "status": "RUNNING",
        "created_at": datetime.now(UTC).isoformat(),
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "group_id": group_id,
        "scope": group.scope,
        "target_zone_id": group.target_zone_id,
        "start": normalize_timestamp(start).isoformat(),
        "end_exclusive": normalize_timestamp(end).isoformat(),
        "stride_seconds": stride_seconds,
        "planned_origins": len(origins),
        "maximum_origins": maximum_origins,
        "maximum_evidence_references": (maximum_evidence_references),
        "source_file_sha256": source_hashes,
        "source_assumptions": environment.assumptions.summary(),
        "feature_file": FEATURE_FILENAME,
        "provenance_file": PROVENANCE_FILENAME,
        "evidence_catalog_file": EVIDENCE_FILENAME,
        "future_targets_included": False,
        "landslide_labels_included": False,
        "model_training_authorized": False,
        "production_approval": False,
    }

    write_json(
        manifest_path,
        manifest,
    )

    schema = None

    identity = None

    catalog: dict[str, int] = {}

    presence_counts: Counter = Counter()

    availability_distribution: Counter = Counter()

    total_references = 0

    completed_rows = 0

    dataset_digest = hashlib.sha256()

    try:
        with (
            gzip.open(
                feature_path,
                "wt",
                encoding="utf-8",
                newline="\n",
            ) as feature_file,
            gzip.open(
                provenance_path,
                "wt",
                encoding="utf-8",
                newline="\n",
            ) as provenance_file,
            gzip.open(
                evidence_path,
                "wt",
                encoding="utf-8",
                newline="\n",
            ) as evidence_file,
        ):
            for origin in origins:
                snapshot = environment.replay.snapshot(
                    origin,
                    zone_ids=zone_ids,
                )

                row = builder.transform(
                    snapshot,
                    group_id=group_id,
                )

                row_schema = validate_feature_row(
                    row,
                    expected_group_id=group_id,
                    expected_origin=origin,
                    expected_schema=schema,
                    expected_identity=identity,
                )

                if schema is None:
                    schema = row_schema

                    identity = row_configuration_identity(row)

                row_id = generate_row_identity(
                    row,
                    source_hashes,
                )

                event_ids = sorted(row["input_event_ids"])

                if total_references + len(event_ids) > maximum_evidence_references:
                    raise ValueError("Dataset evidence reference budget exceeded")

                evidence_indices = []

                for event_id in event_ids:
                    if event_id not in catalog:
                        event_index = len(catalog)

                        catalog[event_id] = event_index

                        write_json_line(
                            evidence_file,
                            {
                                "event_index": event_index,
                                "event_id": event_id,
                            },
                        )

                    evidence_indices.append(catalog[event_id])

                feature_values = [row["features"][key] for key in schema]

                for key, value in zip(
                    schema,
                    feature_values,
                    strict=True,
                ):
                    if value is not None:
                        presence_counts[key] += 1

                availability_distribution[row["usable_sensor_count"]] += 1

                write_json_line(
                    feature_file,
                    {
                        "row_id": row_id,
                        "forecast_origin": row["forecast_origin"],
                        "history_start": row["history_start"],
                        "group_id": group_id,
                        "sensor_count": row["sensor_count"],
                        "usable_sensor_count": row["usable_sensor_count"],
                        "stale_sensor_count": row["stale_sensor_count"],
                        "missing_sensor_count": row["missing_sensor_count"],
                        "degraded_sensor_count": row["degraded_sensor_count"],
                        "feature_values": feature_values,
                    },
                )

                write_json_line(
                    provenance_file,
                    {
                        "row_id": row_id,
                        "input_event_count": len(evidence_indices),
                        "input_event_indices": evidence_indices,
                    },
                )

                dataset_digest.update(row_id.encode("ascii") + b"\n")

                total_references += len(evidence_indices)

                completed_rows += 1

                if completed_rows % 100 == 0 or completed_rows == len(origins):
                    print(f"Completed {completed_rows}/{len(origins)} environmental rows")

        if schema is None or identity is None:
            raise ValueError("No environmental dataset rows generated")

        expected_sensor_count = len(group.members)

        all_usable_rows = availability_distribution.get(
            expected_sensor_count,
            0,
        )

        no_usable_rows = availability_distribution.get(
            0,
            0,
        )

        partial_rows = completed_rows - all_usable_rows - no_usable_rows

        manifest.update(
            {
                "status": "COMPLETED",
                "configuration_identity": identity,
                "row_count": completed_rows,
                "feature_count": len(schema),
                "feature_schema": list(schema),
                "dataset_sha256": dataset_digest.hexdigest(),
                "unique_evidence_count": len(catalog),
                "total_evidence_references": total_references,
                "all_sensors_usable_rows": all_usable_rows,
                "partial_sensors_usable_rows": partial_rows,
                "no_sensors_usable_rows": no_usable_rows,
                "availability_distribution": [
                    {
                        "usable_sensor_count": count,
                        "row_count": availability_distribution.get(
                            count,
                            0,
                        ),
                    }
                    for count in range(expected_sensor_count + 1)
                ],
                "feature_presence_counts": {
                    key: presence_counts.get(
                        key,
                        0,
                    )
                    for key in schema
                },
                "files": {
                    path.name: {
                        "bytes": path.stat().st_size,
                        "sha256": file_sha256(path),
                    }
                    for path in (
                        feature_path,
                        provenance_path,
                        evidence_path,
                    )
                },
                "completed_at": datetime.now(UTC).isoformat(),
                "elapsed_seconds": (time.perf_counter() - started),
            }
        )

        write_json(
            manifest_path,
            manifest,
        )

        return manifest

    except Exception as error:
        manifest.update(
            {
                "status": "FAILED",
                "completed_rows": completed_rows,
                "error_type": type(error).__name__,
                "error": str(error),
                "elapsed_seconds": (time.perf_counter() - started),
            }
        )

        write_json(
            manifest_path,
            manifest,
        )

        raise


def main() -> None:

    parser = argparse.ArgumentParser(
        description=("Build a chronological compressed environmental dataset")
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
        "--start",
        required=True,
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--end",
        required=True,
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--stride",
        type=int,
        default=7200,
    )

    parser.add_argument(
        "--maximum-origins",
        type=int,
        default=DEFAULT_MAXIMUM_ORIGINS,
    )

    parser.add_argument(
        "--maximum-evidence-references",
        type=int,
        default=DEFAULT_MAXIMUM_EVIDENCE_REFERENCES,
    )

    parser.add_argument(
        "--maximum-age-intervals",
        type=float,
        default=2.0,
    )

    parser.add_argument(
        "--output-root",
        default="experiments/c3/research_runs",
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

    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")

    output_directory = Path(args.output_root) / f"hh_multivariate_{timestamp}_{uuid4().hex[:8]}"

    result = export_environmental_dataset(
        environment=environment,
        builder=builder,
        group_id=args.group,
        start=args.start,
        end=args.end,
        stride_seconds=args.stride,
        output_directory=output_directory,
        maximum_origins=args.maximum_origins,
        maximum_evidence_references=(args.maximum_evidence_references),
    )

    summary = {
        key: value
        for key, value in result.items()
        if key
        not in {
            "feature_schema",
            "feature_presence_counts",
        }
    }

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Multivariate dataset saved:",
        output_directory,
    )


if __name__ == "__main__":
    main()
