"""Future environmental target alignment for GeoNex C3 research."""

import argparse
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from components.c3_forecasting.environmental_coverage import (
    load_environment_from_report,
    normalize_timestamp,
    validate_positive_integer,
)
from components.c3_forecasting.environmental_dataset_builder import (
    DATASET_VERSION,
    EVIDENCE_FILENAME,
    FEATURE_FILENAME,
    MANIFEST_FILENAME,
    PROVENANCE_FILENAME,
    file_sha256,
    generate_dataset_origins,
    generate_row_identity,
    validate_feature_row,
    write_json,
    write_json_line,
)
from components.c3_forecasting.environmental_spatial_config import (
    EnvironmentalSpatialConfig,
    configuration_sha256,
    load_spatial_config,
    resolve_spatial_group,
)
from components.c3_forecasting.feature_engineering import FeatureValue
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.hollin_hill_environment import (
    HollinHillEnvironmentalData,
)

TARGET_ALIGNMENT_VERSION = "environmental-target-alignment-1.0.0"

DEFAULT_HORIZONS = (
    1800,
    3600,
    10800,
    21600,
    43200,
    86400,
)

DEFAULT_MAXIMUM_TARGETS = 250000

TARGET_FILENAME = "environmental_targets.jsonl.gz"

TARGET_MANIFEST_FILENAME = "target_manifest.json"

TARGET_STATUSES = (
    "AVAILABLE",
    "PENDING",
    "OUTSIDE_SOURCE_SPAN",
    "MISSING",
    "AMBIGUOUS",
    "UNAVAILABLE",
    "NOT_AVAILABLE_AS_OF",
)


@dataclass(frozen=True, slots=True)
class TargetSensor:
    zone_id: str

    sensor_instance_id: str

    family: str

    canonical_unit: str

    first_observation: datetime | None = None

    last_observation: datetime | None = None

    @property
    def key(self) -> tuple[str, str]:

        return (
            self.zone_id,
            self.sensor_instance_id,
        )


def validate_horizons(
    horizons: tuple[int, ...],
) -> tuple[int, ...]:

    if not horizons:
        raise ValueError("At least one target horizon is required")

    for horizon in horizons:
        validate_positive_integer(
            horizon,
            "Target horizon",
        )

    if len(set(horizons)) != len(horizons):
        raise ValueError("Duplicate target horizons")

    return tuple(sorted(horizons))


def load_completed_manifest(
    dataset_directory: str | Path,
) -> dict:
    """Validate the parent feature dataset before target generation."""

    directory = Path(dataset_directory)

    manifest = json.loads((directory / MANIFEST_FILENAME).read_text(encoding="utf-8-sig"))

    if manifest.get("dataset_version") != DATASET_VERSION:
        raise ValueError("Unsupported environmental dataset version")

    if manifest.get("status") != "COMPLETED":
        raise ValueError("Environmental dataset is not complete")

    if manifest.get("data_purpose") != "RESEARCH":
        raise ValueError("Only research environmental datasets are supported")

    if manifest.get("assessment_context") != "RETROSPECTIVE":
        raise ValueError("Retrospective environmental dataset required")

    for field in (
        "future_targets_included",
        "landslide_labels_included",
        "model_training_authorized",
        "production_approval",
    ):
        if manifest.get(field) is not False:
            raise ValueError(f"Unexpected parent dataset status: {field}")

    expected_filenames = {
        FEATURE_FILENAME,
        PROVENANCE_FILENAME,
        EVIDENCE_FILENAME,
    }

    if set(manifest["files"]) != expected_filenames:
        raise ValueError("Unexpected parent dataset file manifest")

    for filename in expected_filenames:
        path = directory / filename

        entry = manifest["files"][filename]

        if path.stat().st_size != entry["bytes"]:
            raise ValueError(f"Dataset file size mismatch: {filename}")

        if file_sha256(path) != entry["sha256"]:
            raise ValueError(f"Dataset file checksum mismatch: {filename}")

    return manifest


def read_evidence_catalog(
    dataset_directory: str | Path,
    manifest: dict,
) -> tuple[str, ...]:

    catalog = []

    seen_ids = set()

    path = Path(dataset_directory) / EVIDENCE_FILENAME

    with gzip.open(
        path,
        "rt",
        encoding="utf-8",
    ) as file:
        for line in file:
            entry = json.loads(line)

            if entry["event_index"] != len(catalog):
                raise ValueError("Invalid evidence catalog index")

            event_id = entry["event_id"]

            if not isinstance(event_id, str) or not event_id.strip():
                raise ValueError("Invalid evidence catalog identity")

            if event_id in seen_ids:
                raise ValueError("Duplicate evidence catalog identity")

            catalog.append(event_id)

            seen_ids.add(event_id)

    if len(catalog) != manifest["unique_evidence_count"]:
        raise ValueError("Evidence catalog count mismatch")

    return tuple(catalog)


def iter_verified_feature_rows(
    dataset_directory: str | Path,
    manifest: dict,
):
    """Stream verified parent rows and restore their provenance."""

    directory = Path(dataset_directory)

    catalog = read_evidence_catalog(
        directory,
        manifest,
    )

    schema = tuple(manifest["feature_schema"])

    identity = manifest["configuration_identity"]

    origins = generate_dataset_origins(
        start=datetime.fromisoformat(manifest["start"]),
        end=datetime.fromisoformat(manifest["end_exclusive"]),
        stride_seconds=manifest["stride_seconds"],
        maximum_origins=manifest["maximum_origins"],
    )

    if len(origins) != manifest["row_count"]:
        raise ValueError("Parent dataset origin count mismatch")

    digest = hashlib.sha256()

    row_count = 0

    total_references = 0

    with (
        gzip.open(
            directory / FEATURE_FILENAME,
            "rt",
            encoding="utf-8",
        ) as feature_file,
        gzip.open(
            directory / PROVENANCE_FILENAME,
            "rt",
            encoding="utf-8",
        ) as provenance_file,
    ):
        for feature_line, provenance_line, origin in zip(
            feature_file,
            provenance_file,
            origins,
            strict=True,
        ):
            feature_row = json.loads(feature_line)

            provenance = json.loads(provenance_line)

            if feature_row["row_id"] != provenance["row_id"]:
                raise ValueError("Feature and provenance row mismatch")

            if feature_row["group_id"] != manifest["group_id"]:
                raise ValueError("Parent feature group mismatch")

            indices = provenance["input_event_indices"]

            if len(indices) != provenance["input_event_count"]:
                raise ValueError("Parent evidence reference count mismatch")

            if len(set(indices)) != len(indices):
                raise ValueError("Duplicate parent evidence references")

            for index in indices:
                if type(index) is not int or index < 0 or index >= len(catalog):
                    raise ValueError("Invalid parent evidence reference index")

            event_ids = [catalog[index] for index in indices]

            values = feature_row["feature_values"]

            features: dict[str, FeatureValue] = dict(
                zip(
                    schema,
                    values,
                    strict=True,
                )
            )

            reconstructed = {
                **identity,
                "forecast_origin": feature_row["forecast_origin"],
                "history_start": feature_row["history_start"],
                "source_origin": "EXTERNAL",
                "assessment_context": "RETROSPECTIVE",
                "data_purpose": "RESEARCH",
                "sensor_count": feature_row["sensor_count"],
                "usable_sensor_count": feature_row["usable_sensor_count"],
                "stale_sensor_count": feature_row["stale_sensor_count"],
                "missing_sensor_count": feature_row["missing_sensor_count"],
                "degraded_sensor_count": feature_row["degraded_sensor_count"],
                "feature_schema": list(schema),
                "feature_count": len(schema),
                "features": features,
                "input_event_ids": event_ids,
                "input_event_count": len(event_ids),
                "future_target_used": False,
                "model_training_authorized": False,
                "production_approval": False,
            }

            validate_feature_row(
                reconstructed,
                expected_group_id=manifest["group_id"],
                expected_origin=origin,
                expected_schema=schema,
                expected_identity=identity,
            )

            history_start = normalize_timestamp(
                datetime.fromisoformat(reconstructed["history_start"])
            )

            if history_start > origin:
                raise ValueError("Parent feature history starts after origin")

            row_id = generate_row_identity(
                reconstructed,
                manifest["source_file_sha256"],
            )

            if row_id != feature_row["row_id"]:
                raise ValueError("Parent feature row identity mismatch")

            digest.update(row_id.encode("ascii") + b"\n")

            row_count += 1

            total_references += len(event_ids)

            yield feature_row, frozenset(event_ids)

    if row_count != manifest["row_count"]:
        raise ValueError("Parent feature row count mismatch")

    if total_references != manifest["total_evidence_references"]:
        raise ValueError("Parent total evidence reference mismatch")

    if digest.hexdigest() != manifest["dataset_sha256"]:
        raise ValueError("Parent dataset identity mismatch")


def build_target_sensors(
    environment: HollinHillEnvironmentalData,
    spatial_config: EnvironmentalSpatialConfig,
    group_id: str,
) -> tuple[TargetSensor, ...]:

    groups = [group for group in spatial_config.groups if group.group_id == group_id]

    if len(groups) != 1:
        raise ValueError("Unknown or ambiguous target group")

    group = groups[0]

    resolve_spatial_group(
        group,
        environment.registry,
    )

    bounds = {}

    for ingestion in environment.ingestions:
        for observation in ingestion.observations:
            key = (
                observation.zone_id,
                observation.sensor_instance_id,
            )

            timestamp = normalize_timestamp(observation.observed_at)

            if key not in bounds:
                bounds[key] = (
                    timestamp,
                    timestamp,
                )

            else:
                first, last = bounds[key]

                bounds[key] = (
                    min(first, timestamp),
                    max(last, timestamp),
                )

    sensors = []

    for member in sorted(
        group.members,
        key=lambda item: item.sensor_key,
    ):
        sensor = environment.registry.get_sensor(
            member.zone_id,
            member.sensor_instance_id,
        )

        family = environment.registry.get_family(sensor.family)

        first, last = bounds.get(
            member.sensor_key,
            (None, None),
        )

        sensors.append(
            TargetSensor(
                zone_id=member.zone_id,
                sensor_instance_id=member.sensor_instance_id,
                family=sensor.family,
                canonical_unit=family.canonical_unit,
                first_observation=first,
                last_observation=last,
            )
        )

    return tuple(sensors)


def align_environmental_target(
    *,
    replay: HistoricalReplayEngine,
    sensor: TargetSensor,
    forecast_origin: datetime,
    horizon_seconds: int,
    label_cutoff: datetime,
    input_event_ids: frozenset[str],
) -> dict:
    """Resolve an exact future observation without fabricating targets."""

    origin = normalize_timestamp(forecast_origin)

    label_cutoff = normalize_timestamp(label_cutoff)

    validate_positive_integer(
        horizon_seconds,
        "Target horizon",
    )

    target_at = origin + timedelta(seconds=horizon_seconds)

    result = {
        "zone_id": sensor.zone_id,
        "sensor_instance_id": sensor.sensor_instance_id,
        "family": sensor.family,
        "canonical_unit": sensor.canonical_unit,
        "forecast_origin": origin.isoformat(),
        "horizon_seconds": horizon_seconds,
        "target_at": target_at.isoformat(),
        "target_status": "MISSING",
        "actual_value": None,
        "actual_observation_id": None,
        "actual_observed_at": None,
        "actual_assumed_available_at": None,
        "alignment_error_seconds": None,
        "target_kind": "FUTURE_SENSOR_VALUE",
        "measurement_semantics_verified": False,
        "landslide_event_label": None,
        "production_approval": False,
    }

    if target_at > label_cutoff:
        result["target_status"] = "PENDING"

        return result

    if (
        sensor.first_observation is None
        or sensor.last_observation is None
        or target_at < sensor.first_observation
        or target_at > sensor.last_observation
    ):
        result["target_status"] = "OUTSIDE_SOURCE_SPAN"

        return result

    candidates = tuple(
        replay.target_candidates(
            sensor.zone_id,
            sensor.sensor_instance_id,
            start_time=target_at,
            end_time=target_at,
        )
    )

    if not candidates:
        return result

    for candidate in candidates:
        if candidate.observed_at != target_at:
            raise ValueError("Non-exact environmental target candidate")

    available_candidates = tuple(
        candidate for candidate in candidates if candidate.assumed_available_at <= label_cutoff
    )

    if not available_candidates:
        result["target_status"] = "NOT_AVAILABLE_AS_OF"

        return result

    if len(available_candidates) != 1:
        result["target_status"] = "AMBIGUOUS"

        return result

    candidate = available_candidates[0]

    observation = candidate.observation

    if (
        observation.zone_id != sensor.zone_id
        or observation.sensor_instance_id != sensor.sensor_instance_id
        or observation.family != sensor.family
        or observation.canonical_unit != sensor.canonical_unit
    ):
        raise ValueError("Environmental target metadata mismatch")

    if not candidate.is_eligible or candidate.value is None:
        result["target_status"] = "UNAVAILABLE"

        return result

    actual_id = observation.observation_id

    if actual_id in input_event_ids:
        raise ValueError("Future target appears in feature input evidence")

    result.update(
        {
            "target_status": "AVAILABLE",
            "actual_value": candidate.value,
            "actual_observation_id": actual_id,
            "actual_observed_at": (candidate.observed_at.isoformat()),
            "actual_assumed_available_at": (candidate.assumed_available_at.isoformat()),
            "alignment_error_seconds": 0.0,
        }
    )

    return result


def validate_environment_identity(
    environment: HollinHillEnvironmentalData,
    spatial_config: EnvironmentalSpatialConfig,
    manifest: dict,
) -> None:

    identity = manifest["configuration_identity"]

    if environment.metadata["source_file_sha256"] != (manifest["source_file_sha256"]):
        raise ValueError("Environmental target source identity mismatch")

    if environment.assumptions.summary() != (manifest["source_assumptions"]):
        raise ValueError("Environmental source assumptions changed")

    if configuration_sha256(environment.registry.config) != (identity["registry_sha256"]):
        raise ValueError("Environmental target registry mismatch")

    if configuration_sha256(spatial_config) != (identity["spatial_config_sha256"]):
        raise ValueError("Environmental spatial configuration mismatch")

    if environment.replay.policy_sha256 != (identity["replay_policy_sha256"]):
        raise ValueError("Environmental target replay policy mismatch")


def export_environmental_targets(
    *,
    environment: HollinHillEnvironmentalData,
    spatial_config: EnvironmentalSpatialConfig,
    dataset_directory: str | Path,
    output_directory: str | Path,
    label_cutoff: datetime,
    horizons: tuple[int, ...] = DEFAULT_HORIZONS,
    maximum_targets: int = DEFAULT_MAXIMUM_TARGETS,
) -> dict:

    label_cutoff = normalize_timestamp(label_cutoff)

    horizons = validate_horizons(horizons)

    validate_positive_integer(
        maximum_targets,
        "Maximum targets",
    )

    parent = load_completed_manifest(dataset_directory)

    validate_environment_identity(
        environment,
        spatial_config,
        parent,
    )

    sensors = build_target_sensors(
        environment,
        spatial_config,
        parent["group_id"],
    )

    potential_targets = parent["row_count"] * len(sensors) * len(horizons)

    if potential_targets > maximum_targets:
        raise ValueError("Environmental target budget exceeded")

    directory = Path(output_directory)

    if directory.exists():
        raise FileExistsError(f"Target directory already exists: {directory}")

    directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    output_path = directory / TARGET_FILENAME

    manifest_path = directory / TARGET_MANIFEST_FILENAME

    manifest = {
        "target_alignment_version": TARGET_ALIGNMENT_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "status": "RUNNING",
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "parent_dataset_sha256": parent["dataset_sha256"],
        "source_file_sha256": parent["source_file_sha256"],
        "configuration_identity": parent["configuration_identity"],
        "group_id": parent["group_id"],
        "label_cutoff": label_cutoff.isoformat(),
        "candidate_horizons_seconds": list(horizons),
        "target_sensor_count": len(sensors),
        "parent_row_count": parent["row_count"],
        "potential_targets": potential_targets,
        "target_alignment_policy": "EXACT",
        "target_file": TARGET_FILENAME,
        "source_metadata_verified": False,
        "landslide_event_labels_included": False,
        "model_training_authorized": False,
        "production_approval": False,
    }

    write_json(
        manifest_path,
        manifest,
    )

    counts = Counter()

    group_counts = defaultdict(Counter)

    group_actual_ids = defaultdict(set)

    completed_rows = 0

    target_count = 0

    try:
        with gzip.open(
            output_path,
            "wt",
            encoding="utf-8",
            newline="\n",
        ) as file:
            for row, event_ids in iter_verified_feature_rows(
                dataset_directory,
                parent,
            ):
                if row["sensor_count"] != len(sensors):
                    raise ValueError("Parent sensor membership count mismatch")

                origin = normalize_timestamp(datetime.fromisoformat(row["forecast_origin"]))

                for sensor in sensors:
                    for horizon in horizons:
                        target = align_environmental_target(
                            replay=environment.replay,
                            sensor=sensor,
                            forecast_origin=origin,
                            horizon_seconds=horizon,
                            label_cutoff=label_cutoff,
                            input_event_ids=event_ids,
                        )

                        target["row_id"] = row["row_id"]

                        target["group_id"] = parent["group_id"]

                        status = target["target_status"]

                        key = (
                            sensor.zone_id,
                            sensor.sensor_instance_id,
                            sensor.family,
                            sensor.canonical_unit,
                            horizon,
                        )

                        counts[status] += 1

                        group_counts[key][status] += 1

                        if status == "AVAILABLE":
                            group_actual_ids[key].add(target["actual_observation_id"])

                        write_json_line(
                            file,
                            target,
                        )

                        target_count += 1

                completed_rows += 1

                if completed_rows % 500 == 0 or completed_rows == parent["row_count"]:
                    print(f"Aligned {completed_rows}/{parent['row_count']} feature rows")

        if target_count != potential_targets:
            raise ValueError("Environmental target count mismatch")

        groups = []

        for key in sorted(group_counts):
            zone_id, sensor_id, family, unit, horizon = key

            statuses = group_counts[key]

            total = sum(statuses.values())

            available = statuses.get(
                "AVAILABLE",
                0,
            )

            groups.append(
                {
                    "zone_id": zone_id,
                    "sensor_instance_id": sensor_id,
                    "family": family,
                    "canonical_unit": unit,
                    "horizon_seconds": horizon,
                    "total_targets": total,
                    "available_targets": available,
                    "unique_actual_targets": len(group_actual_ids[key]),
                    "coverage": (available / total if total else None),
                    "status_counts": {
                        status: statuses.get(status, 0) for status in TARGET_STATUSES
                    },
                }
            )

        manifest.update(
            {
                "status": "COMPLETED",
                "completed_rows": completed_rows,
                "total_targets": target_count,
                "available_targets": counts.get(
                    "AVAILABLE",
                    0,
                ),
                "unavailable_targets": (target_count - counts.get("AVAILABLE", 0)),
                "target_coverage": (
                    counts.get("AVAILABLE", 0) / target_count if target_count else None
                ),
                "target_group_count": len(groups),
                "status_counts": {status: counts.get(status, 0) for status in TARGET_STATUSES},
                "groups": groups,
                "target_file_sha256": file_sha256(output_path),
                "target_file_bytes": (output_path.stat().st_size),
                "completed_at": (datetime.now(UTC).isoformat()),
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
                "written_targets": target_count,
                "error_type": type(error).__name__,
                "error": str(error),
            }
        )

        write_json(
            manifest_path,
            manifest,
        )

        raise


def main() -> None:

    parser = argparse.ArgumentParser(
        description=("Align exact future targets with an environmental research dataset")
    )

    parser.add_argument(
        "--dataset-directory",
        required=True,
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
        "--label-cutoff",
        required=True,
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--horizon",
        type=int,
        action="append",
    )

    parser.add_argument(
        "--maximum-targets",
        type=int,
        default=DEFAULT_MAXIMUM_TARGETS,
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

    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")

    output_directory = Path(args.output_root) / f"hh_targets_{timestamp}_{uuid4().hex[:8]}"

    result = export_environmental_targets(
        environment=environment,
        spatial_config=spatial_config,
        dataset_directory=args.dataset_directory,
        output_directory=output_directory,
        label_cutoff=args.label_cutoff,
        horizons=(tuple(args.horizon) if args.horizon else DEFAULT_HORIZONS),
        maximum_targets=args.maximum_targets,
    )

    print(
        json.dumps(
            {key: value for key, value in result.items() if key != "groups"},
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Environmental target dataset:",
        output_directory,
    )


if __name__ == "__main__":
    main()
