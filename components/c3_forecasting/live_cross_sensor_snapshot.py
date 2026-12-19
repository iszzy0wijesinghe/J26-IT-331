"""Generate cross-sensor features from verified live C3 snapshots."""

import argparse
import json
import sys
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from components.c3_forecasting.cross_sensor_config import (
    CrossSensorConfig,
    load_cross_sensor_config,
)
from components.c3_forecasting.cross_sensor_features import (
    CrossSensorFeatureEngineer,
)
from components.c3_forecasting.feature_engineering import (
    FeatureRow,
)
from components.c3_forecasting.live_data_readiness import (
    validate_forecast_origin,
    validate_source_origin,
)
from components.c3_forecasting.live_feature_snapshot import (
    LIVE_FEATURE_SNAPSHOT_VERSION,
    canonical_sha256,
    serialize_feature_row,
    validate_feature_values,
)
from components.c3_forecasting.live_snapshot_service import (
    load_verified_snapshot,
    verify_snapshot_integrity,
    write_snapshot,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    load_sensor_registry,
)
from shared.enums.domain import SourceOrigin

CROSS_SENSOR_SNAPSHOT_VERSION = "live-cross-sensor-snapshot-1.0.0"


def parse_timestamp(value: str) -> datetime:
    """Parse a timezone-aware snapshot timestamp."""

    return validate_forecast_origin(datetime.fromisoformat(value))


def json_default(value: Any):
    """Serialize supported metadata values."""

    if isinstance(value, datetime):
        return value.isoformat()

    if isinstance(value, Enum):
        return value.value

    raise TypeError(f"Unsupported serialization type: {type(value).__name__}")


def validate_parent_snapshot(
    snapshot: dict[str, Any],
    registry: SensorRegistry,
) -> tuple[SourceOrigin, datetime]:
    """Verify identity and compatibility of a parent snapshot."""

    verify_snapshot_integrity(snapshot)

    if snapshot.get("snapshot_version") != LIVE_FEATURE_SNAPSHOT_VERSION:
        raise ValueError("Unsupported parent snapshot version")

    source_origin = validate_source_origin(SourceOrigin(snapshot["source_origin"]))

    forecast_origin = parse_timestamp(
        snapshot["forecast_origin"],
    )

    if snapshot["registry_version"] != registry.version:
        raise ValueError("Snapshot registry version mismatch")

    expected_registry_sha256 = canonical_sha256(registry.config.model_dump(mode="json"))

    if snapshot["registry_sha256"] != (expected_registry_sha256):
        raise ValueError("Snapshot registry checksum mismatch")

    readiness = snapshot["readiness"]

    if readiness["source_origin"] != source_origin.value:
        raise ValueError("Readiness source origin mismatch")

    if parse_timestamp(readiness["forecast_origin"]) != forecast_origin:
        raise ValueError("Readiness forecast origin mismatch")

    if readiness["registry_version"] != registry.version:
        raise ValueError("Readiness registry version mismatch")

    prohibited_flags = (
        "predictions_generated",
        "forecasting_authorized",
        "automatic_warning_authorized",
        "production_approval",
    )

    for name in prohibited_flags:
        if snapshot.get(name) is not False:
            raise ValueError(f"Unexpected parent authorization state: {name}")

    if snapshot["generated_feature_row_count"] != len(snapshot["feature_rows"]):
        raise ValueError("Parent feature row count mismatch")

    return source_origin, forecast_origin


def reconstruct_feature_rows(
    *,
    snapshot: dict[str, Any],
    registry: SensorRegistry,
) -> tuple[FeatureRow, ...]:
    """Reconstruct typed sensor features from verified JSON data."""

    source_origin, forecast_origin = validate_parent_snapshot(
        snapshot,
        registry,
    )

    ready_keys = {
        (
            sensor["zone_id"],
            sensor["sensor_instance_id"],
        )
        for sensor in snapshot["readiness"]["sensors"]
        if sensor["enabled"] and not sensor["is_backup_sensor"] and sensor["basic_data_ready"]
    }

    rows = []
    seen_keys = set()

    for stored_row in snapshot["feature_rows"]:
        key = (
            stored_row["zone_id"],
            stored_row["sensor_instance_id"],
        )

        if key not in ready_keys:
            raise ValueError(f"Feature row is not from a ready primary sensor: {key}")

        if key in seen_keys:
            raise ValueError(f"Duplicate sensor feature row: {key}")

        seen_keys.add(key)

        features = stored_row["features"]

        validate_feature_values(features)

        feature_names = sorted(features)

        if stored_row["feature_names"] != feature_names:
            raise ValueError("Stored feature names mismatch")

        if stored_row["feature_count"] != len(feature_names):
            raise ValueError("Stored feature count mismatch")

        if stored_row["feature_schema_sha256"] != (canonical_sha256(feature_names)):
            raise ValueError("Feature schema checksum mismatch")

        input_event_ids = stored_row["input_event_ids"]

        if (
            not isinstance(input_event_ids, list)
            or not input_event_ids
            or not all(isinstance(value, str) and value.strip() for value in input_event_ids)
        ):
            raise ValueError("Invalid sensor evidence provenance")

        if stored_row["input_event_count"] != len(input_event_ids):
            raise ValueError("Input event count mismatch")

        row = FeatureRow(
            zone_id=stored_row["zone_id"],
            sensor_instance_id=stored_row["sensor_instance_id"],
            family=stored_row["family"],
            canonical_unit=stored_row["canonical_unit"],
            source_origin=SourceOrigin(
                stored_row["source_origin"],
            ),
            forecast_origin=parse_timestamp(
                stored_row["forecast_origin"],
            ),
            feature_version=stored_row["feature_version"],
            registry_version=stored_row["registry_version"],
            calibration_version=stored_row["calibration_version"],
            features=dict(features),
            input_event_ids=tuple(input_event_ids),
        )

        reserialized = serialize_feature_row(
            row=row,
            registry=registry,
            forecast_origin=forecast_origin,
            source_origin=source_origin,
            allowed_event_ids=set(input_event_ids),
        )

        if reserialized != stored_row:
            raise ValueError("Reconstructed feature content mismatch")

        rows.append(row)

    return tuple(
        sorted(
            rows,
            key=lambda row: (
                row.zone_id,
                row.sensor_instance_id,
            ),
        )
    )


def serialize_zone_feature_row(
    *,
    row,
    source_origin: SourceOrigin,
    forecast_origin: datetime,
    zone_input_event_ids: set[str],
) -> dict[str, Any]:
    """Serialize cross-sensor features and verify zone provenance."""

    if row.source_origin != source_origin:
        raise ValueError("Zone feature source mismatch")

    if row.forecast_origin != forecast_origin:
        raise ValueError("Zone feature forecast origin mismatch")

    raw = asdict(row)

    if "features" not in raw:
        raise ValueError("Zone feature values are missing")

    if "input_event_ids" not in raw:
        raise ValueError("Zone feature provenance is missing")

    features = raw["features"]

    validate_feature_values(features)

    if not set(raw["input_event_ids"]).issubset(zone_input_event_ids):
        raise ValueError("Zone features reference evidence from another zone")

    serialized = json.loads(
        json.dumps(
            raw,
            default=json_default,
            allow_nan=False,
        )
    )

    feature_names = sorted(features)

    serialized["feature_names"] = feature_names

    serialized["feature_count"] = len(feature_names)

    serialized["available_feature_count"] = sum(value is not None for value in features.values())

    serialized["missing_feature_count"] = sum(value is None for value in features.values())

    serialized["feature_schema_sha256"] = canonical_sha256(feature_names)

    return serialized


def build_live_cross_sensor_snapshot(
    *,
    snapshot: dict[str, Any],
    registry: SensorRegistry,
    config: CrossSensorConfig | None = None,
) -> dict[str, Any]:
    """Extend an existing sensor snapshot with zone-level features."""

    if config is None:
        config = load_cross_sensor_config()

    if config.include_backup_sensors:
        raise ValueError(
            "Live primary-only snapshots cannot enable standalone backup sensor features"
        )

    source_origin, forecast_origin = validate_parent_snapshot(
        snapshot,
        registry,
    )

    sensor_rows = reconstruct_feature_rows(
        snapshot=snapshot,
        registry=registry,
    )

    zone_event_ids = {}

    for row in sensor_rows:
        zone_event_ids.setdefault(
            row.zone_id,
            set(),
        ).update(row.input_event_ids)

    zone_rows = []
    issue_count = 0

    if sensor_rows:
        engineer = CrossSensorFeatureEngineer(
            registry=registry,
            config=config,
        )

        result = engineer.transform(sensor_rows)

        issue_count = result.total_issues

        seen_zones = set()

        for row in result.rows:
            if row.zone_id not in zone_event_ids:
                raise ValueError("Cross-sensor feature uses an unknown zone")

            if row.zone_id in seen_zones:
                raise ValueError("Duplicate cross-sensor zone feature row")

            seen_zones.add(row.zone_id)

            zone_rows.append(
                serialize_zone_feature_row(
                    row=row,
                    source_origin=source_origin,
                    forecast_origin=forecast_origin,
                    zone_input_event_ids=zone_event_ids[row.zone_id],
                )
            )

    zone_rows.sort(key=lambda row: row["zone_id"])

    if not sensor_rows:
        status = "NO_SENSOR_FEATURE_ROWS"

    elif not zone_rows:
        status = "NO_ZONE_FEATURE_ROWS"

    elif issue_count:
        status = "CROSS_SENSOR_FEATURES_WITH_ISSUES"

    elif len(zone_rows) < len(zone_event_ids):
        status = "PARTIAL_ZONE_FEATURES"

    else:
        status = "CROSS_SENSOR_FEATURES_AVAILABLE"

    output = deepcopy(snapshot)

    parent_checksum = output.pop("snapshot_sha256")

    output.update(
        {
            "snapshot_version": CROSS_SENSOR_SNAPSHOT_VERSION,
            "parent_snapshot_version": snapshot["snapshot_version"],
            "parent_snapshot_sha256": parent_checksum,
            "cross_sensor_version": config.cross_sensor_version,
            "cross_sensor_config_sha256": canonical_sha256(config.model_dump(mode="json")),
            "cross_sensor_configuration": config.model_dump(mode="json"),
            "cross_sensor_status": status,
            "cross_sensor_input_row_count": len(sensor_rows),
            "input_zone_count": len(zone_event_ids),
            "generated_zone_feature_row_count": len(zone_rows),
            "cross_sensor_issue_count": issue_count,
            "cross_sensor_features_generated": bool(zone_rows),
            "total_zone_available_features": sum(
                row["available_feature_count"] for row in zone_rows
            ),
            "total_zone_missing_features": sum(row["missing_feature_count"] for row in zone_rows),
            "zone_feature_rows": zone_rows,
            "full_feature_schema_validated": False,
            "model_compatibility_validated": False,
            "predictions_generated": False,
            "forecasting_authorized": False,
            "automatic_warning_authorized": False,
            "production_approval": False,
        }
    )

    output["snapshot_sha256"] = canonical_sha256(output)

    return output


def build_cross_sensor_summary(
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Create a concise summary of combined feature generation."""

    verify_snapshot_integrity(snapshot)

    keys = (
        "snapshot_version",
        "source_origin",
        "forecast_origin",
        "parent_snapshot_sha256",
        "cross_sensor_version",
        "cross_sensor_status",
        "registered_sensor_count",
        "generated_feature_row_count",
        "cross_sensor_input_row_count",
        "input_zone_count",
        "generated_zone_feature_row_count",
        "cross_sensor_issue_count",
        "total_zone_available_features",
        "total_zone_missing_features",
        "cross_sensor_features_generated",
        "predictions_generated",
        "production_approval",
        "snapshot_sha256",
    )

    return {key: snapshot[key] for key in keys}


def main(
    argv: list[str] | None = None,
) -> int:
    """Generate a cross-sensor snapshot from a local input file."""

    parser = argparse.ArgumentParser(
        description=("Generate source-scoped GeoNex cross-sensor features")
    )

    parser.add_argument(
        "--snapshot",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--cross-sensor-config",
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
        if arguments.output.exists():
            raise FileExistsError(f"Output already exists: {arguments.output}")

        if arguments.registry is None:
            registry = SensorRegistry()

        else:
            registry = SensorRegistry(load_sensor_registry(arguments.registry))

        if arguments.cross_sensor_config is None:
            config = load_cross_sensor_config()

        else:
            config = CrossSensorConfig.model_validate_json(
                arguments.cross_sensor_config.read_text(
                    encoding="utf-8-sig",
                )
            )

        parent = load_verified_snapshot(
            arguments.snapshot,
        )

        snapshot = build_live_cross_sensor_snapshot(
            snapshot=parent,
            registry=registry,
            config=config,
        )

        output = write_snapshot(
            snapshot,
            arguments.output,
        )

        print(
            json.dumps(
                build_cross_sensor_summary(snapshot),
                indent=4,
            )
        )

        print(f"Cross-sensor snapshot: {output}")

        return 0

    except (OSError, ValueError) as error:
        print(
            f"[ERROR] {error}",
            file=sys.stderr,
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
