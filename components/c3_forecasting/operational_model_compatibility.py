"""Metadata compatibility checks for C3 operational model candidates."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from components.c3_forecasting.live_cross_sensor_snapshot import (
    CROSS_SENSOR_SNAPSHOT_VERSION,
)
from components.c3_forecasting.live_data_readiness import (
    validate_forecast_origin,
)
from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
    validate_feature_values,
)
from components.c3_forecasting.live_snapshot_service import (
    load_verified_snapshot,
    verify_snapshot_integrity,
)
from shared.enums.domain import SourceOrigin

COMPATIBILITY_VERSION = "operational-model-compatibility-1.0.0"


Sha256 = Annotated[
    str,
    Field(pattern=r"^[a-f0-9]{64}$"),
]

PositiveSeconds = Annotated[
    int,
    Field(strict=True, gt=0),
]


class ModelFeatureReference(BaseModel):
    """A single ordered input expected by a trained model."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    scope: Literal["SENSOR", "ZONE"]

    sensor_instance_id: str | None = None

    feature_name: str = Field(
        min_length=1,
    )

    feature_schema_sha256: Sha256

    allow_missing: bool = False

    @model_validator(mode="after")
    def validate_reference(self):

        if self.scope == "SENSOR" and not self.sensor_instance_id:
            raise ValueError("Sensor feature requires a sensor instance ID")

        if self.scope == "ZONE" and self.sensor_instance_id is not None:
            raise ValueError("Zone feature must not contain a sensor instance ID")

        return self


class OperationalModelManifest(BaseModel):
    """Compatibility metadata for one target and forecast horizon."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    manifest_version: Literal["1.0.0"] = "1.0.0"

    model_id: str = Field(min_length=1)

    source_origin: SourceOrigin

    zone_id: str = Field(min_length=1)

    target_sensor_instance_id: str = Field(min_length=1)

    target_family: str = Field(min_length=1)

    target_canonical_unit: str = Field(min_length=1)

    target_calibration_version: str = Field(min_length=1)

    horizon_seconds: PositiveSeconds

    registry_sha256: Sha256

    readiness_policy_sha256: Sha256

    feature_config_sha256: Sha256

    cross_sensor_config_sha256: Sha256

    training_dataset_sha256: Sha256

    evaluation_report_sha256: Sha256

    model_artifact_sha256: Sha256

    training_data_cutoff: datetime

    evaluation_completed_at: datetime

    feature_references: tuple[
        ModelFeatureReference,
        ...,
    ] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_manifest(self):

        if self.source_origin == SourceOrigin.EXTERNAL:
            raise ValueError("External research model is not an operational candidate")

        cutoff = validate_forecast_origin(
            self.training_data_cutoff,
        )

        evaluated_at = validate_forecast_origin(
            self.evaluation_completed_at,
        )

        if evaluated_at < cutoff:
            raise ValueError("Evaluation cannot precede training data cutoff")

        keys = [
            (
                reference.scope,
                reference.sensor_instance_id,
                reference.feature_name,
            )
            for reference in self.feature_references
        ]

        if len(keys) != len(set(keys)):
            raise ValueError("Model contains duplicate feature references")

        return self


def validate_snapshot(
    snapshot: dict[str, Any],
) -> None:
    """Validate the expected operational feature snapshot format."""

    verify_snapshot_integrity(snapshot)

    if snapshot.get("snapshot_version") != (CROSS_SENSOR_SNAPSHOT_VERSION):
        raise ValueError("Expected a live cross-sensor snapshot")

    if SourceOrigin(snapshot["source_origin"]) == SourceOrigin.EXTERNAL:
        raise ValueError("External snapshot cannot be used in this pipeline")

    validate_forecast_origin(datetime.fromisoformat(snapshot["forecast_origin"]))

    for name in (
        "predictions_generated",
        "forecasting_authorized",
        "automatic_warning_authorized",
        "production_approval",
    ):
        if snapshot.get(name) is not False:
            raise ValueError(f"Unexpected snapshot authorization state: {name}")

    if len(snapshot["feature_rows"]) != (snapshot["generated_feature_row_count"]):
        raise ValueError("Sensor feature row count mismatch")

    if len(snapshot["zone_feature_rows"]) != (snapshot["generated_zone_feature_row_count"]):
        raise ValueError("Zone feature row count mismatch")


def build_feature_indexes(
    snapshot: dict[str, Any],
) -> tuple[dict, dict]:
    """Build indexes while verifying feature row identity."""

    sensor_index = {}
    zone_index = {}

    origin = validate_forecast_origin(datetime.fromisoformat(snapshot["forecast_origin"]))

    for row in snapshot["feature_rows"]:
        if row["source_origin"] != snapshot["source_origin"]:
            raise ValueError("Mixed sensor feature source")

        row_origin = validate_forecast_origin(datetime.fromisoformat(row["forecast_origin"]))

        if row_origin != origin:
            raise ValueError("Sensor feature timestamp mismatch")

        key = (
            row["zone_id"],
            row["sensor_instance_id"],
        )

        if key in sensor_index:
            raise ValueError("Duplicate sensor feature row")

        validate_feature_values(row["features"])

        if row["feature_schema_sha256"] != canonical_sha256(sorted(row["features"])):
            raise ValueError("Sensor feature schema mismatch")

        sensor_index[key] = row

    for row in snapshot["zone_feature_rows"]:
        if row["source_origin"] != snapshot["source_origin"]:
            raise ValueError("Mixed zone feature source")

        row_origin = validate_forecast_origin(datetime.fromisoformat(row["forecast_origin"]))

        if row_origin != origin:
            raise ValueError("Zone feature timestamp mismatch")

        key = row["zone_id"]

        if key in zone_index:
            raise ValueError("Duplicate zone feature row")

        validate_feature_values(row["features"])

        if row["feature_schema_sha256"] != canonical_sha256(sorted(row["features"])):
            raise ValueError("Zone feature schema mismatch")

        zone_index[key] = row

    return sensor_index, zone_index


def evaluate_model_compatibility(
    *,
    snapshot: dict[str, Any],
    manifest: OperationalModelManifest | None = None,
    requested_horizon_seconds: int | None = None,
) -> dict[str, Any]:
    """Evaluate metadata without loading or authorizing a model."""

    validate_snapshot(snapshot)

    if requested_horizon_seconds is not None and (
        isinstance(requested_horizon_seconds, bool)
        or not isinstance(requested_horizon_seconds, int)
        or requested_horizon_seconds <= 0
    ):
        raise ValueError("Invalid requested horizon")

    sensor_index, zone_index = build_feature_indexes(
        snapshot,
    )

    forecast_origin = validate_forecast_origin(datetime.fromisoformat(snapshot["forecast_origin"]))

    issues = []
    ordered_inputs = []

    manifest_checksum = None
    requested_horizon = requested_horizon_seconds

    if manifest is None:
        issues.append("NO_MODEL_MANIFEST")

    else:
        manifest_checksum = canonical_sha256(
            manifest.model_dump(mode="json"),
        )

        if requested_horizon is None:
            requested_horizon = manifest.horizon_seconds

        if manifest.source_origin.value != (snapshot["source_origin"]):
            issues.append("SOURCE_ORIGIN_MISMATCH")

        if requested_horizon != manifest.horizon_seconds:
            issues.append("HORIZON_NOT_SUPPORTED")

        hash_fields = (
            "registry_sha256",
            "readiness_policy_sha256",
            "feature_config_sha256",
            "cross_sensor_config_sha256",
        )

        for name in hash_fields:
            if getattr(manifest, name) != snapshot[name]:
                issues.append(f"{name.upper()}_MISMATCH")

        if manifest.training_data_cutoff > forecast_origin:
            issues.append("TRAINING_DATA_AFTER_FORECAST_ORIGIN")

        if manifest.evaluation_completed_at > forecast_origin:
            issues.append("EVALUATION_AFTER_FORECAST_ORIGIN")

        target_key = (
            manifest.zone_id,
            manifest.target_sensor_instance_id,
        )

        readiness = snapshot["readiness"]

        ready_keys = {
            (
                sensor["zone_id"],
                sensor["sensor_instance_id"],
            )
            for sensor in readiness["sensors"]
            if sensor["enabled"] and not sensor["is_backup_sensor"] and sensor["basic_data_ready"]
        }

        if target_key not in ready_keys:
            issues.append("TARGET_SENSOR_NOT_READY")

        target_row = sensor_index.get(target_key)

        if target_row is None:
            issues.append("TARGET_FEATURE_ROW_UNAVAILABLE")

        else:
            if target_row["family"] != manifest.target_family:
                issues.append("TARGET_FAMILY_MISMATCH")

            if target_row["canonical_unit"] != (manifest.target_canonical_unit):
                issues.append("TARGET_UNIT_MISMATCH")

            if target_row["calibration_version"] != (manifest.target_calibration_version):
                issues.append("TARGET_CALIBRATION_MISMATCH")

        for reference in manifest.feature_references:
            label = (
                f"{reference.scope}:"
                f"{reference.sensor_instance_id or manifest.zone_id}:"
                f"{reference.feature_name}"
            )

            if reference.scope == "SENSOR":
                key = (
                    manifest.zone_id,
                    reference.sensor_instance_id,
                )

                input_row = sensor_index.get(key)

                if key not in ready_keys:
                    issues.append(f"INPUT_SENSOR_NOT_READY:{label}")

                    continue

            else:
                input_row = zone_index.get(manifest.zone_id)

            if input_row is None:
                issues.append(f"INPUT_ROW_UNAVAILABLE:{label}")
                continue

            if input_row["feature_schema_sha256"] != (reference.feature_schema_sha256):
                issues.append(f"INPUT_SCHEMA_MISMATCH:{label}")
                continue

            if reference.feature_name not in input_row["features"]:
                issues.append(f"INPUT_FEATURE_UNAVAILABLE:{label}")
                continue

            value = input_row["features"][reference.feature_name]

            if value is None and not reference.allow_missing:
                issues.append(f"MISSING_REQUIRED_INPUT:{label}")
                continue

            ordered_inputs.append(
                {
                    "scope": reference.scope,
                    "sensor_instance_id": (reference.sensor_instance_id),
                    "feature_name": reference.feature_name,
                    "value": value,
                }
            )

    compatible = (
        manifest is not None
        and not issues
        and len(ordered_inputs) == len(manifest.feature_references)
    )

    if manifest is None:
        status = "NO_MODEL_MANIFEST"

    elif compatible:
        status = "METADATA_COMPATIBLE"

    else:
        status = "INCOMPATIBLE"

    if not compatible:
        ordered_inputs = []

    report = {
        "compatibility_version": COMPATIBILITY_VERSION,
        "status": status,
        "source_origin": snapshot["source_origin"],
        "forecast_origin": snapshot["forecast_origin"],
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "model_id": (manifest.model_id if manifest is not None else None),
        "manifest_sha256": manifest_checksum,
        "zone_id": (manifest.zone_id if manifest is not None else None),
        "target_sensor_instance_id": (
            manifest.target_sensor_instance_id if manifest is not None else None
        ),
        "requested_horizon_seconds": requested_horizon,
        "manifest_horizon_seconds": (manifest.horizon_seconds if manifest is not None else None),
        "metadata_compatible": compatible,
        "ordered_input_count": len(ordered_inputs),
        "ordered_inputs": ordered_inputs,
        "issues": issues,
        "model_artifact_verified": False,
        "evaluation_evidence_verified": False,
        "model_artifact_loaded": False,
        "predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["compatibility_report_sha256"] = canonical_sha256(report)

    return report


def load_operational_manifest(
    path: str | Path,
) -> OperationalModelManifest:
    """Load a strictly validated operational model manifest."""

    return OperationalModelManifest.model_validate_json(
        Path(path).read_text(
            encoding="utf-8-sig",
        )
    )


def main(
    argv: list[str] | None = None,
) -> int:
    """Inspect compatibility for a verified feature snapshot."""

    parser = argparse.ArgumentParser(description="Check C3 operational model compatibility")

    parser.add_argument(
        "--snapshot",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--horizon-seconds",
        type=int,
        default=None,
    )

    arguments = parser.parse_args(argv)

    try:
        snapshot = load_verified_snapshot(
            arguments.snapshot,
        )

        manifest = (
            load_operational_manifest(
                arguments.manifest,
            )
            if arguments.manifest is not None
            else None
        )

        report = evaluate_model_compatibility(
            snapshot=snapshot,
            manifest=manifest,
            requested_horizon_seconds=(arguments.horizon_seconds),
        )

        print(
            json.dumps(
                report,
                indent=4,
                ensure_ascii=False,
            )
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
