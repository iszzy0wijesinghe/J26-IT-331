"""Build source-specific C3 historical training examples from Golden evidence."""

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from math import isfinite
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError

from components.c3_forecasting.config import load_golden_schema
from components.c3_forecasting.golden_reader import (
    GoldenDBReader,
    GoldenRecord,
)
from components.c3_forecasting.live_cross_sensor_snapshot import (
    build_live_cross_sensor_snapshot,
)
from components.c3_forecasting.live_data_readiness import (
    LiveReadinessConfig,
    validate_forecast_origin,
    validate_source_origin,
)
from components.c3_forecasting.live_feature_snapshot import (
    build_live_feature_snapshot,
    canonical_sha256,
)
from components.c3_forecasting.sensor_registry import (
    SensorDefinition,
    SensorRegistry,
    load_sensor_registry,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalPoint,
    HistoricalTimelineBuilder,
)
from database.session import create_database_engine
from shared.enums.domain import SourceOrigin

DATASET_VERSION = "operational-dataset-1.0.0"


class OperationalDatasetConfig(BaseModel):
    """Bounded historical replay and dynamic target configuration."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    source_origin: SourceOrigin

    start_time: datetime

    end_time: datetime

    label_cutoff: datetime

    origin_stride_seconds: int = Field(
        default=1800,
        strict=True,
        gt=0,
    )

    horizons_seconds: tuple[int, ...] = Field(
        min_length=1,
    )

    maximum_origins: int = Field(
        default=128,
        gt=0,
    )

    maximum_planned_examples: int = Field(
        default=4096,
        gt=0,
    )

    maximum_input_records: int = Field(
        default=250000,
        gt=0,
    )

    @model_validator(mode="after")
    def validate_configuration(self):

        validate_source_origin(
            self.source_origin,
        )

        start = validate_forecast_origin(
            self.start_time,
        )

        end = validate_forecast_origin(
            self.end_time,
        )

        cutoff = validate_forecast_origin(
            self.label_cutoff,
        )

        if start >= end:
            raise ValueError("Dataset start must precede end")

        if end > cutoff:
            raise ValueError("Label cutoff must not precede dataset end")

        if any(horizon <= 0 for horizon in self.horizons_seconds):
            raise ValueError("Forecast horizons must be positive")

        if len(set(self.horizons_seconds)) != len(self.horizons_seconds):
            raise ValueError("Duplicate forecast horizons")

        return self


def generate_forecast_origins(
    config: OperationalDatasetConfig,
) -> tuple[datetime, ...]:
    """Generate forecast origins on an end-exclusive time grid."""

    current = validate_forecast_origin(
        config.start_time,
    )

    end = validate_forecast_origin(
        config.end_time,
    )

    stride = timedelta(
        seconds=config.origin_stride_seconds,
    )

    origins = []

    while current < end:
        if len(origins) >= config.maximum_origins:
            raise ValueError("Historical replay origin limit exceeded")

        origins.append(current)

        current += stride

    return tuple(origins)


def enabled_primary_sensors(
    registry: SensorRegistry,
) -> tuple[SensorDefinition, ...]:
    """Return enabled primary prediction targets."""

    return tuple(
        sorted(
            (
                sensor
                for sensor in registry.list_sensors(
                    enabled_only=True,
                )
                if sensor.backup_for_sensor_id is None
            ),
            key=lambda sensor: (
                sensor.zone_id,
                sensor.sensor_instance_id,
            ),
        )
    )


def records_available_at_origin(
    *,
    records: list[GoldenRecord],
    forecast_origin: datetime,
    source_origin: SourceOrigin,
    lookback_seconds: int,
) -> list[GoldenRecord]:
    """Select only evidence known at the historical forecast origin."""

    history_start = forecast_origin - timedelta(
        seconds=lookback_seconds,
    )

    return [
        record
        for record in records
        if record.source_origin == source_origin
        and record.observation.observed_at >= history_start
        and record.is_available_as_of(forecast_origin)
    ]


def build_actual_index(
    *,
    records: list[GoldenRecord],
    source_origin: SourceOrigin,
    label_cutoff: datetime,
) -> dict[
    tuple[str, str, datetime],
    HistoricalPoint,
]:
    """Build conflict-aware actual labels separately from inputs."""

    timeline = HistoricalTimelineBuilder().build(
        records,
        forecast_origin=label_cutoff,
        source_origins=[source_origin],
    )

    index = {}

    for history in timeline.histories:
        for point in history.points:
            key = (
                history.zone_id,
                history.sensor_instance_id,
                point.observed_at,
            )

            if key in index:
                raise ValueError("Duplicate actual target timestamp")

            index[key] = point

    return index


def resolve_actual_target(
    *,
    sensor: SensorDefinition,
    target_at: datetime,
    label_cutoff: datetime,
    registry: SensorRegistry,
    actual_index: dict,
) -> dict[str, Any]:
    """Resolve a strict, exact-timestamp actual target."""

    result = {
        "actual_status": "ACTUAL_MISSING",
        "actual_value": None,
        "actual_observation_id": None,
        "actual_event_id": None,
        "actual_observed_at": None,
        "actual_available_at": None,
        "actual_stored_at": None,
        "actual_eligible": False,
        "actual_is_estimated": False,
    }

    if target_at >= label_cutoff:
        result["actual_status"] = "TARGET_PENDING"

        return result

    key = (
        sensor.zone_id,
        sensor.sensor_instance_id,
        target_at,
    )

    point = actual_index.get(key)

    if point is None:
        return result

    result.update(
        {
            "actual_observation_id": point.golden_observation_id,
            "actual_event_id": point.event_id,
            "actual_observed_at": point.observed_at.isoformat(),
            "actual_available_at": max(
                point.available_at,
                point.stored_at,
            ).isoformat(),
            "actual_stored_at": point.stored_at.isoformat(),
            "actual_is_estimated": point.is_estimated,
        }
    )

    if (
        point.is_missing
        or point.is_estimated
        or point.value is None
        or point.trust_label != "TRUSTED"
        or point.credibility_label
        not in {
            "CLEAN",
            "VALID_EVENT",
        }
    ):
        result["actual_status"] = "ACTUAL_INELIGIBLE"

        return result

    try:
        normalized_value = registry.normalize(
            zone_id=sensor.zone_id,
            sensor_instance_id=sensor.sensor_instance_id,
            device_id=point.device_id,
            value=point.value,
            unit=point.unit,
        )

    except (ValueError, LookupError):
        result["actual_status"] = "ACTUAL_NORMALIZATION_FAILED"

        return result

    if normalized_value is None or not isfinite(normalized_value):
        result["actual_status"] = "ACTUAL_NORMALIZATION_FAILED"

        return result

    result.update(
        {
            "actual_status": "ACTUAL_AVAILABLE",
            "actual_value": normalized_value,
            "actual_eligible": True,
        }
    )

    return result


def build_operational_dataset(
    *,
    records: list[GoldenRecord],
    registry: SensorRegistry,
    config: OperationalDatasetConfig,
    readiness_config: LiveReadinessConfig | None = None,
    rejected_record_count: int = 0,
) -> dict[str, Any]:
    """Replay historical inputs and attach separately resolved labels."""

    if readiness_config is None:
        readiness_config = LiveReadinessConfig()

    if len(records) > config.maximum_input_records:
        raise ValueError("Historical input record limit exceeded")

    if rejected_record_count < 0:
        raise ValueError("Rejected record count cannot be negative")

    origins = generate_forecast_origins(config)

    sensors = enabled_primary_sensors(registry)

    horizons = sorted(config.horizons_seconds)

    planned_count = len(origins) * len(sensors) * len(horizons)

    if planned_count > config.maximum_planned_examples:
        raise ValueError("Planned training example limit exceeded")

    cutoff = validate_forecast_origin(
        config.label_cutoff,
    )

    actual_index = build_actual_index(
        records=records,
        source_origin=config.source_origin,
        label_cutoff=cutoff,
    )

    snapshots = []
    rows = []

    if sensors:
        for origin in origins:
            available_records = records_available_at_origin(
                records=records,
                forecast_origin=origin,
                source_origin=config.source_origin,
                lookback_seconds=(readiness_config.lookback_seconds),
            )

            timeline = HistoricalTimelineBuilder().build(
                available_records,
                forecast_origin=origin,
                source_origins=[config.source_origin],
            )

            sensor_snapshot = build_live_feature_snapshot(
                timeline=timeline,
                registry=registry,
                source_origin=config.source_origin,
                readiness_config=readiness_config,
            )

            snapshot = build_live_cross_sensor_snapshot(
                snapshot=sensor_snapshot,
                registry=registry,
            )

            snapshots.append(snapshot)

            feature_index = {
                (
                    row["zone_id"],
                    row["sensor_instance_id"],
                ): row
                for row in snapshot["feature_rows"]
            }

            for sensor in sensors:
                family = registry.get_family(
                    sensor.family,
                )

                feature_row = feature_index.get(
                    (
                        sensor.zone_id,
                        sensor.sensor_instance_id,
                    )
                )

                baseline_value = (
                    feature_row["features"].get("latest_value") if feature_row is not None else None
                )

                for horizon in horizons:
                    target_at = origin + timedelta(
                        seconds=horizon,
                    )

                    actual = resolve_actual_target(
                        sensor=sensor,
                        target_at=target_at,
                        label_cutoff=cutoff,
                        registry=registry,
                        actual_index=actual_index,
                    )

                    example_available = feature_row is not None and actual["actual_eligible"]

                    row = {
                        "source_origin": (config.source_origin.value),
                        "zone_id": sensor.zone_id,
                        "sensor_instance_id": (sensor.sensor_instance_id),
                        "family": sensor.family,
                        "canonical_unit": family.canonical_unit,
                        "calibration_version": (sensor.calibration_version),
                        "forecast_origin": origin.isoformat(),
                        "target_at": target_at.isoformat(),
                        "horizon_seconds": horizon,
                        "feature_snapshot_sha256": (snapshot["snapshot_sha256"]),
                        "feature_row_available": (feature_row is not None),
                        "baseline_value": baseline_value,
                        "example_available": example_available,
                        "partition": "UNASSIGNED",
                        **actual,
                    }

                    row["example_id"] = canonical_sha256(
                        {
                            "source_origin": row["source_origin"],
                            "zone_id": row["zone_id"],
                            "sensor_instance_id": row["sensor_instance_id"],
                            "forecast_origin": row["forecast_origin"],
                            "horizon_seconds": horizon,
                        }
                    )

                    rows.append(row)

    available_examples = sum(row["example_available"] for row in rows)

    if not sensors:
        status = "NO_REGISTERED_PRIMARY_SENSORS"

    elif available_examples == 0:
        status = "NO_TRAINING_EXAMPLES"

    else:
        status = "DATASET_EXAMPLES_AVAILABLE"

    report = {
        "dataset_version": DATASET_VERSION,
        "assessment_context": "RETROSPECTIVE_LOCAL_DATASET",
        "source_origin": config.source_origin.value,
        "status": status,
        "configuration": config.model_dump(mode="json"),
        "readiness_configuration": (readiness_config.model_dump(mode="json")),
        "registry_version": registry.version,
        "registry_sha256": canonical_sha256(registry.config.model_dump(mode="json")),
        "input_record_count": len(records),
        "rejected_record_count": rejected_record_count,
        "registered_primary_sensor_count": len(sensors),
        "forecast_origin_count": len(origins),
        "horizons_seconds": horizons,
        "planned_example_count": planned_count,
        "available_example_count": available_examples,
        "missing_feature_example_count": sum(not row["feature_row_available"] for row in rows),
        "missing_actual_example_count": sum(
            row["actual_status"] == "ACTUAL_MISSING" for row in rows
        ),
        "pending_target_count": sum(row["actual_status"] == "TARGET_PENDING" for row in rows),
        "ineligible_actual_example_count": sum(
            row["actual_status"]
            in {
                "ACTUAL_INELIGIBLE",
                "ACTUAL_NORMALIZATION_FAILED",
            }
            for row in rows
        ),
        "feature_snapshot_count": len(snapshots),
        "chronological_split_completed": False,
        "model_training_authorized": False,
        "models_trained": False,
        "predictions_generated": False,
        "production_approval": False,
        "feature_snapshots": snapshots,
        "examples": rows,
    }

    report["dataset_sha256"] = canonical_sha256(report)

    return report


def read_operational_dataset(
    *,
    reader: GoldenDBReader,
    registry: SensorRegistry,
    config: OperationalDatasetConfig,
    readiness_config: LiveReadinessConfig | None = None,
) -> dict[str, Any]:
    """Read source evidence once and reconstruct historical examples."""

    if readiness_config is None:
        readiness_config = LiveReadinessConfig()

    cutoff = validate_forecast_origin(
        config.label_cutoff,
    )

    start = validate_forecast_origin(
        config.start_time,
    )

    history_start = start - timedelta(
        seconds=readiness_config.lookback_seconds,
    )

    result = reader.read(
        as_of=cutoff,
        source_origins=[config.source_origin],
        start_time=history_start,
        end_time=cutoff,
    )

    return build_operational_dataset(
        records=result.records,
        registry=registry,
        config=config,
        readiness_config=readiness_config,
        rejected_record_count=len(result.rejected_records),
    )


def write_operational_dataset(
    dataset: dict[str, Any],
    output: str | Path,
) -> Path:
    """Persist a verified local training dataset without overwriting."""

    payload = {key: value for key, value in dataset.items() if key != "dataset_sha256"}

    if dataset.get("dataset_sha256") != canonical_sha256(payload):
        raise ValueError("Dataset checksum verification failed")

    path = Path(output)

    encoded = json.dumps(
        dataset,
        indent=2,
        ensure_ascii=False,
        allow_nan=False,
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    created = False

    try:
        with path.open(
            "x",
            encoding="utf-8",
        ) as stream:
            created = True
            stream.write(encoded)
            stream.write("\n")

    except OSError:
        if created:
            path.unlink(missing_ok=True)

        raise

    return path


def main(
    argv: list[str] | None = None,
) -> int:
    """Generate a local historical dataset from the shared Golden DB."""

    parser = argparse.ArgumentParser(description="Build a C3 operational historical dataset")

    parser.add_argument(
        "--source-origin",
        required=True,
        choices=[origin.value for origin in SourceOrigin if origin != SourceOrigin.EXTERNAL],
    )

    parser.add_argument("--start", required=True)

    parser.add_argument("--end", required=True)

    parser.add_argument("--label-cutoff", required=True)

    parser.add_argument(
        "--stride-seconds",
        type=int,
        default=1800,
    )

    parser.add_argument(
        "--horizons",
        nargs="+",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--golden-schema",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    arguments = parser.parse_args(argv)

    engine = None

    try:
        if arguments.output.exists():
            raise FileExistsError(f"Output already exists: {arguments.output}")

        config = OperationalDatasetConfig(
            source_origin=SourceOrigin(arguments.source_origin),
            start_time=datetime.fromisoformat(arguments.start),
            end_time=datetime.fromisoformat(arguments.end),
            label_cutoff=datetime.fromisoformat(arguments.label_cutoff),
            origin_stride_seconds=arguments.stride_seconds,
            horizons_seconds=tuple(arguments.horizons),
        )

        if config.label_cutoff > datetime.now(UTC):
            raise ValueError("Label cutoff cannot be in the future")

        registry = (
            SensorRegistry()
            if arguments.registry is None
            else SensorRegistry(load_sensor_registry(arguments.registry))
        )

        golden_config = (
            load_golden_schema()
            if arguments.golden_schema is None
            else load_golden_schema(arguments.golden_schema)
        )

        engine = create_database_engine()

        reader = GoldenDBReader(
            engine=engine,
            config=golden_config,
        )

        dataset = read_operational_dataset(
            reader=reader,
            registry=registry,
            config=config,
        )

        path = write_operational_dataset(
            dataset,
            arguments.output,
        )

        summary = {
            key: value
            for key, value in dataset.items()
            if key
            not in {
                "feature_snapshots",
                "examples",
            }
        }

        print(
            json.dumps(
                summary,
                indent=4,
            )
        )

        print(f"Operational dataset: {path}")

        return 0

    except SQLAlchemyError as error:
        print(
            f"[ERROR] Golden DB read failed: {type(error).__name__}",
            file=sys.stderr,
        )

        return 1

    except (OSError, ValueError, OverflowError) as error:
        print(
            f"[ERROR] {error}",
            file=sys.stderr,
        )

        return 1

    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
