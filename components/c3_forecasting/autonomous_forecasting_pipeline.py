"""Autonomous development forecasting cycle for GeoNex C3."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting.model_lifecycle_manager import (
    canonical_sha256,
    load_json,
    parse_time,
    verify_checksum,
    write_report,
)

PIPELINE_VERSION = "autonomous-forecasting-pipeline-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("autonomous_pipeline_config.json")

DEFAULT_PROFILE_PATH = Path(__file__).with_name("integration_profile.json")

MODULE_PREFIX = "components.c3_forecasting"


class AutonomousPipelineConfig(BaseModel):
    """Configuration for the autonomous C3 cycle."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = Field(min_length=1)

    learn_environmental_thresholds: bool = True

    stage_timeout_seconds: int = Field(
        default=900,
        gt=0,
        strict=True,
    )

    threshold_policy_path: str = Field(min_length=1)

    lifecycle_inference_config_path: str = Field(min_length=1)

    lifecycle_state_path: str = Field(min_length=1)

    landslide_ledger_path: str = Field(min_length=1)


def load_autonomous_pipeline_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> AutonomousPipelineConfig:
    """Load the autonomous pipeline configuration."""

    return AutonomousPipelineConfig.model_validate(load_json(path))


def validate_profile(
    profile: dict,
) -> None:
    """Validate required integration profile fields."""

    source = profile["source_origin"]

    if not isinstance(source, str) or not re.fullmatch(
        r"[A-Z][A-Z0-9_]{0,63}",
        source,
    ):
        raise ValueError("Invalid integration source origin")

    if source == "EXTERNAL":
        raise ValueError("External research data cannot be used in the autonomous live pipeline")

    if profile.get("environment") != "DEVELOPMENT":
        raise ValueError("Only development execution is supported")

    ZoneInfo(profile["timezone"])

    configuration = profile["configuration_paths"]

    storage = profile["storage_paths"]

    for field in (
        "golden_schema",
        "sensor_registry",
        "feature_config",
        "cross_sensor_config",
    ):
        if not configuration.get(field):
            raise ValueError(f"Missing configuration path: {field}")

    for field in (
        "live_snapshots",
        "operational_models",
    ):
        if not storage.get(field):
            raise ValueError(f"Missing storage path: {field}")


@contextmanager
def execution_lock(
    path: str | Path,
):
    """Prevent overlapping autonomous cycles.

    SQLite releases the transaction lock when the
    process or database connection terminates.
    """

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with closing(
        sqlite3.connect(
            path,
            timeout=0.0,
        )
    ) as connection:
        try:
            connection.execute("BEGIN IMMEDIATE")

        except sqlite3.OperationalError as error:
            if "locked" in str(error).lower():
                raise RuntimeError("Another autonomous C3 cycle is running") from error

            raise

        try:
            yield

        finally:
            connection.rollback()


def new_run_directory(
    root: str | Path,
    source_origin: str,
) -> Path:
    """Allocate a unique directory for a forecasting cycle."""

    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")

    run_id = f"c3_cycle_{source_origin.lower()}_{timestamp}_{uuid4().hex[:8]}"

    directory = Path(root) / run_id

    directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    return directory


def execute_module(
    module: str,
    arguments: list[str],
    *,
    log_path: str | Path,
    timeout_seconds: int,
) -> None:
    """Execute an existing C3 Python module safely."""

    command = [
        sys.executable,
        "-u",
        "-m",
        f"{MODULE_PREFIX}.{module}",
        *arguments,
    ]

    log_path = Path(log_path)

    try:
        with log_path.open(
            "x",
            encoding="utf-8",
        ) as log:
            result = subprocess.run(
                command,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout_seconds,
                check=False,
            )

    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{module} exceeded its execution timeout") from error

    if result.returncode != 0:
        raise RuntimeError(f"{module} failed with exit code {result.returncode}. See {log_path}")


def module_options(
    module: str,
    timeout_seconds: int,
) -> set[str]:
    """Discover supported options for an existing CLI."""

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            f"{MODULE_PREFIX}.{module}",
            "--help",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
        check=True,
    )

    return set(
        re.findall(
            r"--[a-z][a-z0-9-]*",
            result.stdout,
        )
    )


def cross_sensor_arguments(
    profile: dict,
    *,
    timeout_seconds: int,
) -> list[str]:
    """Preserve configured cross-sensor input paths."""

    configuration = profile["configuration_paths"]

    registry = Path(configuration["sensor_registry"]).resolve()

    cross_config = Path(configuration["cross_sensor_config"]).resolve()

    default_registry = Path(__file__).with_name("sensor_registry.json").resolve()

    default_cross_config = Path(__file__).with_name("cross_sensor_config.json").resolve()

    if registry == default_registry and cross_config == default_cross_config:
        # Existing CLI defaults already refer to
        # the exact integration profile paths.
        return []

    options = module_options(
        "live_cross_sensor_snapshot",
        timeout_seconds,
    )

    arguments = []

    if registry != default_registry:
        if "--registry" not in options:
            raise ValueError("Cross-sensor CLI does not expose the required custom registry option")

        arguments.extend(
            [
                "--registry",
                str(registry),
            ]
        )

    if cross_config != default_cross_config:
        if "--cross-sensor-config" in options:
            flag = "--cross-sensor-config"

        elif "--config" in options:
            flag = "--config"

        else:
            raise ValueError(
                "Cross-sensor CLI does not expose the required custom configuration option"
            )

        arguments.extend(
            [
                flag,
                str(cross_config),
            ]
        )

    return arguments


def validate_stage_document(
    document: dict,
    *,
    checksum_field: str,
    version_field: str,
    expected_version: str,
    source_origin: str,
) -> None:
    """Verify one generated stage document."""

    verify_checksum(
        document,
        checksum_field,
    )

    if document.get(version_field) != expected_version:
        raise ValueError(f"Unexpected stage version: {version_field}")

    if document.get("source_origin") != source_origin:
        raise ValueError("Stage source origin mismatch")

    if document.get("production_approval") is not False:
        raise ValueError("Unexpected production authorization")


def run_stage(
    *,
    name: str,
    module: str,
    arguments: list[str],
    output_path: Path,
    version_field: str,
    expected_version: str,
    checksum_field: str,
    source_origin: str,
    config: AutonomousPipelineConfig,
    stages: list[dict],
) -> dict:
    """Execute, verify and report a pipeline stage."""

    started_at = datetime.now(UTC)

    log_path = output_path.with_suffix(".log")

    event = {
        "stage": name,
        "module": module,
        "started_at": started_at.isoformat(),
        "completed_at": None,
        "status": "RUNNING",
        "module_status": None,
        "output_path": str(output_path.resolve()),
        "log_path": str(log_path.resolve()),
        "output_sha256": None,
        "error": None,
    }

    stages.append(event)

    try:
        execute_module(
            module,
            [
                *arguments,
                "--output",
                str(output_path),
            ],
            log_path=log_path,
            timeout_seconds=(config.stage_timeout_seconds),
        )

        document = load_json(output_path)

        validate_stage_document(
            document,
            checksum_field=checksum_field,
            version_field=version_field,
            expected_version=expected_version,
            source_origin=source_origin,
        )

        event["status"] = "COMPLETED"

        event["module_status"] = document.get(
            "status",
            document.get("cross_sensor_status"),
        )

        event["output_sha256"] = document[checksum_field]

        return document

    except Exception as error:
        event["status"] = "FAILED"

        event["error"] = f"{type(error).__name__}: {error}"

        raise

    finally:
        completed = datetime.now(UTC)

        event["completed_at"] = completed.isoformat()

        event["duration_seconds"] = (completed - started_at).total_seconds()


def validate_snapshot_relationship(
    sensor_snapshot: dict,
    cross_snapshot: dict,
) -> None:
    """Verify that cross-sensor features belong to this cycle."""

    if cross_snapshot["parent_snapshot_sha256"] != sensor_snapshot["snapshot_sha256"]:
        raise ValueError("Cross-sensor parent snapshot mismatch")

    if cross_snapshot["source_origin"] != sensor_snapshot["source_origin"]:
        raise ValueError("Cross-sensor source mismatch")

    if parse_time(cross_snapshot["forecast_origin"]) != parse_time(
        sensor_snapshot["forecast_origin"]
    ):
        raise ValueError("Cross-sensor forecast origin mismatch")

    # Verify that the same sensor registry was used
    # in both feature generation stages.
    if cross_snapshot["registry_sha256"] != sensor_snapshot["registry_sha256"]:
        raise ValueError("Cross-sensor registry mismatch")

    # The existing snapshot service exposes database
    # completion in its CLI summary, but the persisted
    # snapshot format does not require this field.
    #
    # Successful subprocess execution and snapshot
    # integrity are checked separately by run_stage().
    #
    # If a newer snapshot explicitly provides this
    # field, an incomplete snapshot must be rejected.
    if (
        "database_snapshot_completed" in sensor_snapshot
        and sensor_snapshot["database_snapshot_completed"] is not True
    ):
        raise ValueError("Golden database snapshot did not complete")


def validate_threshold_context(
    threshold_report: dict,
    snapshot: dict,
) -> None:
    """Prevent incompatible or postdated threshold evidence."""

    if threshold_report["source_origin"] != snapshot["source_origin"]:
        raise ValueError("Environmental threshold source mismatch")

    if threshold_report["registry_sha256"] != snapshot["registry_sha256"]:
        raise ValueError("Environmental threshold registry mismatch")

    if parse_time(threshold_report["learned_as_of"]) > parse_time(snapshot["forecast_origin"]):
        raise ValueError("Threshold evidence postdates forecast origin")

    if threshold_report.get("descriptive_environmental_thresholds_only") is not True:
        raise ValueError("Unexpected environmental threshold purpose")


def native_report_index(
    inference_report: dict,
) -> dict:
    """Index and validate original native inference reports."""

    indexed = {}

    for entry in inference_report["native_reports"]:
        native = entry["report"]

        verify_checksum(
            native,
            "inference_report_sha256",
        )

        if (
            native["source_origin"] != inference_report["source_origin"]
            or native["snapshot_sha256"] != inference_report["snapshot_sha256"]
            or parse_time(native["forecast_origin"])
            != parse_time(inference_report["forecast_origin"])
        ):
            raise ValueError("Native inference report identity mismatch")

        if native.get("production_approval") is not False:
            raise ValueError("Native inference authorization mismatch")

        key = native["inference_report_sha256"]

        if key in indexed:
            if indexed[key] != entry:
                raise ValueError("Conflicting native inference identity")

        indexed[key] = entry

    return indexed


def validate_active_forecast(
    *,
    entry: dict,
    inference_report: dict,
    native_reports: dict,
) -> dict:
    """Verify a dashboard candidate against its original forecast."""

    verify_checksum(
        entry,
        "entry_sha256",
    )

    if entry["role"] != "ACTIVE":
        raise ValueError("Challenger cannot enter active forecast timeline")

    kind = entry["kind"]

    if kind not in (
        "ENVIRONMENTAL",
        "LANDSLIDE",
    ):
        raise ValueError("Unsupported active forecast kind")

    native_entry = native_reports[entry["parent_inference_report_sha256"]]

    for field in (
        "kind",
        "role",
        "candidate_id",
    ):
        if native_entry[field] != entry[field]:
            raise ValueError("Active forecast parent identity mismatch")

    forecast = entry["forecast"]

    native = native_entry["report"]

    collection = native["predictions"] if kind == "ENVIRONMENTAL" else native["forecast_windows"]

    if forecast not in collection:
        raise ValueError("Active forecast missing from native report")

    if (
        forecast["source_origin"] != inference_report["source_origin"]
        or forecast["snapshot_sha256"] != inference_report["snapshot_sha256"]
        or parse_time(forecast["forecast_origin"])
        != parse_time(inference_report["forecast_origin"])
    ):
        raise ValueError("Active forecast cycle identity mismatch")

    if forecast.get("production_approval") is not False:
        raise ValueError("Unexpected forecast authorization")

    if kind == "ENVIRONMENTAL":
        if forecast["prediction_status"] != "DEVELOPMENT_SENSOR_FORECAST":
            raise ValueError("Invalid environmental forecast status")

    else:
        if forecast["status"] != "DEVELOPMENT_SCORE_AVAILABLE":
            raise ValueError("Invalid landslide forecast status")

    horizon = forecast["horizon_seconds"]

    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon <= 0:
        raise ValueError("Invalid active forecast horizon")

    origin = parse_time(forecast["forecast_origin"])

    target = parse_time(forecast["target_at"])

    if target != origin + timedelta(seconds=horizon):
        raise ValueError("Active forecast target mismatch")

    return forecast


def build_dashboard_timeline(
    *,
    inference_report: dict,
    timezone_name: str,
    as_of: datetime,
) -> dict:
    """Group active development forecasts by their exact local dates."""

    verify_checksum(
        inference_report,
        "lifecycle_inference_sha256",
    )

    if inference_report.get("production_approval") is not False:
        raise ValueError("Unexpected lifecycle inference authorization")

    as_of = parse_time(as_of)

    origin = parse_time(inference_report["forecast_origin"])

    if as_of < origin:
        raise ValueError("Timeline cutoff precedes forecast origin")

    timezone = ZoneInfo(timezone_name)

    active = inference_report["active_forecasts"]

    if len(active) != inference_report["active_forecast_count"]:
        raise ValueError("Active forecast count mismatch")

    native_reports = native_report_index(inference_report)

    by_date = {}

    seen_slots = set()

    available_points = []

    expired_count = 0

    for entry in active:
        forecast = validate_active_forecast(
            entry=entry,
            inference_report=inference_report,
            native_reports=native_reports,
        )

        slot_id = entry["slot_id"]

        if slot_id in seen_slots:
            raise ValueError("Multiple active forecasts for one slot")

        seen_slots.add(slot_id)

        target_at = parse_time(forecast["target_at"])

        if target_at <= as_of:
            expired_count += 1

            continue

        local_target = target_at.astimezone(timezone)

        local_date = local_target.date().isoformat()

        kind = entry["kind"]

        point = {
            "kind": kind,
            "role": "ACTIVE",
            "slot_id": slot_id,
            "candidate_id": entry["candidate_id"],
            "zone_id": forecast["zone_id"],
            "sensor_instance_id": forecast.get("sensor_instance_id"),
            "forecast_origin": origin.isoformat(),
            "target_at": target_at.isoformat(),
            "local_target_at": (local_target.isoformat()),
            "target_local_date": local_date,
            "horizon_seconds": forecast["horizon_seconds"],
            "original_forecast": forecast,
            "parent_entry_sha256": entry["entry_sha256"],
            "parent_inference_report_sha256": entry["parent_inference_report_sha256"],
            "risk_classification_available": False,
            "production_approval": False,
        }

        if kind == "ENVIRONMENTAL":
            point.update(
                {
                    "predicted_value": forecast["predicted_value"],
                    "canonical_unit": forecast["canonical_unit"],
                    "family": forecast["family"],
                    "landslide_development_score": None,
                }
            )

        else:
            point.update(
                {
                    "predicted_value": None,
                    "canonical_unit": None,
                    "family": None,
                    "landslide_development_score": (forecast["calibrated_development_score"]),
                    "field_probability_verified": False,
                }
            )

        point["timeline_point_sha256"] = canonical_sha256(point)

        by_date.setdefault(
            local_date,
            [],
        ).append(point)

        available_points.append(point)

    days = []

    for local_date, points in sorted(by_date.items()):
        ordered = sorted(
            points,
            key=lambda point: (
                point["target_at"],
                point["zone_id"],
                point["kind"],
                point["sensor_instance_id"] or "",
            ),
        )

        days.append(
            {
                "local_date": local_date,
                "forecast_point_count": len(ordered),
                "environmental_point_count": sum(
                    point["kind"] == "ENVIRONMENTAL" for point in ordered
                ),
                "landslide_point_count": sum(point["kind"] == "LANDSLIDE" for point in ordered),
                "daily_landslide_probability": None,
                "forecast_points": ordered,
            }
        )

    horizons = sorted({point["horizon_seconds"] for point in available_points})

    zones = sorted({point["zone_id"] for point in available_points})

    zone_capabilities = []

    for zone in zones:
        zone_points = [point for point in available_points if point["zone_id"] == zone]

        by_target = {}

        for point in zone_points:
            key = (
                point["kind"],
                point["sensor_instance_id"] or "",
            )

            by_target.setdefault(
                key,
                set(),
            ).add(point["horizon_seconds"])

        targets = []

        for key, values in sorted(by_target.items()):
            targets.append(
                {
                    "kind": key[0],
                    "sensor_instance_id": (key[1] or None),
                    "available_horizons_seconds": (sorted(values)),
                    "maximum_available_horizon_seconds": (max(values)),
                }
            )

        zone_capabilities.append(
            {
                "zone_id": zone,
                "targets": targets,
            }
        )

    timeline = {
        "timeline_version": ("autonomous-dashboard-timeline-1.0.0"),
        "status": (
            "ACTIVE_DEVELOPMENT_TIMELINE_AVAILABLE" if available_points else "NO_ACTIVE_FORECASTS"
        ),
        "source_origin": inference_report["source_origin"],
        "snapshot_sha256": inference_report["snapshot_sha256"],
        "forecast_origin": origin.isoformat(),
        "timeline_as_of": as_of.isoformat(),
        "timezone": timezone_name,
        "parent_lifecycle_inference_sha256": (inference_report["lifecycle_inference_sha256"]),
        "input_active_forecast_count": len(active),
        "available_forecast_count": len(available_points),
        "expired_forecast_count": expired_count,
        "zone_count": len(zones),
        "day_count": len(days),
        "available_horizons_seconds": horizons,
        "maximum_available_horizon_seconds": (max(horizons) if horizons else None),
        "zone_capabilities": zone_capabilities,
        "days": days,
        "challenger_forecasts_included": False,
        "dynamic_horizon_enabled": True,
        "continuous_coverage_verified": False,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "threshold_comparisons_performed": False,
        "uncertainty_calibration_performed": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    timeline["timeline_sha256"] = canonical_sha256(timeline)

    return timeline


def atomic_write_json(
    path: str | Path,
    document: dict,
) -> None:
    """Atomically replace a latest-success reference."""

    path = Path(path)

    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")

    try:
        with temporary.open(
            "x",
            encoding="utf-8",
        ) as handle:
            json.dump(
                document,
                handle,
                indent=4,
                ensure_ascii=False,
                allow_nan=False,
            )

            handle.write("\n")

            handle.flush()

            os.fsync(handle.fileno())

        os.replace(
            temporary,
            path,
        )

    finally:
        temporary.unlink(missing_ok=True)


def run_autonomous_cycle(
    *,
    profile: dict,
    config: AutonomousPipelineConfig,
    run_root: str | Path | None = None,
    trust_local_models: bool = False,
    record_development_forecasts: bool = False,
) -> dict:
    """Run a complete forward development forecasting cycle."""

    validate_profile(profile)

    if record_development_forecasts and not trust_local_models:
        raise ValueError(
            "Explicit local model trust is required before recording development forecasts"
        )

    source = profile["source_origin"]

    configuration = profile["configuration_paths"]

    storage = profile["storage_paths"]

    live_directory = Path(storage["live_snapshots"]).resolve()

    root = Path(run_root).resolve() if run_root is not None else live_directory / "autonomous_runs"

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    lock_path = root / ("autonomous_execution.sqlite3")

    with execution_lock(lock_path):
        directory = new_run_directory(
            root,
            source,
        )

        started = datetime.now(UTC)

        stages = []

        artifacts = {}

        threshold_report = None

        sensor_snapshot = None

        cross_snapshot = None

        inference_report = None

        timeline = None

        error_message = None

        try:
            if config.learn_environmental_thresholds:
                threshold_path = directory / "environmental_thresholds.json"

                threshold_report = run_stage(
                    name="ENVIRONMENTAL_THRESHOLD_LEARNING",
                    module="environmental_threshold_learning",
                    arguments=[
                        "--source-origin",
                        source,
                        "--registry",
                        configuration["sensor_registry"],
                        "--golden-schema",
                        configuration["golden_schema"],
                        "--policy",
                        config.threshold_policy_path,
                    ],
                    output_path=threshold_path,
                    version_field="threshold_version",
                    expected_version=("environmental-threshold-learning-1.0.0"),
                    checksum_field=("threshold_report_sha256"),
                    source_origin=source,
                    config=config,
                    stages=stages,
                )

                artifacts["environmental_thresholds"] = str(threshold_path)

            sensor_path = directory / "sensor_snapshot.json"

            sensor_arguments = [
                "--source-origin",
                source,
                "--registry",
                configuration["sensor_registry"],
                "--golden-schema",
                configuration["golden_schema"],
                "--feature-config",
                configuration["feature_config"],
            ]

            readiness = configuration.get("readiness_config")

            if readiness:
                sensor_arguments.extend(
                    [
                        "--readiness-config",
                        readiness,
                    ]
                )

            sensor_snapshot = run_stage(
                name="GOLDEN_SENSOR_SNAPSHOT",
                module="live_snapshot_service",
                arguments=sensor_arguments,
                output_path=sensor_path,
                version_field="snapshot_version",
                expected_version=("live-feature-snapshot-1.0.0"),
                checksum_field="snapshot_sha256",
                source_origin=source,
                config=config,
                stages=stages,
            )

            artifacts["sensor_snapshot"] = str(sensor_path)

            cross_path = directory / "cross_sensor_snapshot.json"

            cross_arguments = [
                "--snapshot",
                str(sensor_path),
                *cross_sensor_arguments(
                    profile,
                    timeout_seconds=(config.stage_timeout_seconds),
                ),
            ]

            cross_snapshot = run_stage(
                name="CROSS_SENSOR_SNAPSHOT",
                module="live_cross_sensor_snapshot",
                arguments=cross_arguments,
                output_path=cross_path,
                version_field="snapshot_version",
                expected_version=("live-cross-sensor-snapshot-1.0.0"),
                checksum_field="snapshot_sha256",
                source_origin=source,
                config=config,
                stages=stages,
            )

            validate_snapshot_relationship(
                sensor_snapshot,
                cross_snapshot,
            )

            artifacts["cross_sensor_snapshot"] = str(cross_path)

            if threshold_report is not None:
                validate_threshold_context(
                    threshold_report,
                    cross_snapshot,
                )

            inference_path = directory / "lifecycle_inference.json"

            inference_arguments = [
                "--snapshot",
                str(cross_path),
                "--config",
                config.lifecycle_inference_config_path,
                "--state",
                config.lifecycle_state_path,
                "--registry-directory",
                storage["operational_models"],
            ]

            if trust_local_models:
                inference_arguments.append("--trust-local-models")

            if record_development_forecasts:
                inference_arguments.extend(
                    [
                        "--environmental-ledger",
                        str(live_directory / "operational_forecast_ledger.sqlite3"),
                        "--landslide-ledger",
                        config.landslide_ledger_path,
                        "--record-development-forecasts",
                    ]
                )

            inference_report = run_stage(
                name="LIFECYCLE_INFERENCE",
                module="lifecycle_inference",
                arguments=inference_arguments,
                output_path=inference_path,
                version_field=("lifecycle_inference_version"),
                expected_version=("lifecycle-inference-1.0.0"),
                checksum_field=("lifecycle_inference_sha256"),
                source_origin=source,
                config=config,
                stages=stages,
            )

            if inference_report["snapshot_sha256"] != cross_snapshot[
                "snapshot_sha256"
            ] or parse_time(inference_report["forecast_origin"]) != parse_time(
                cross_snapshot["forecast_origin"]
            ):
                raise ValueError("Lifecycle inference snapshot mismatch")

            artifacts["lifecycle_inference"] = str(inference_path)

            native_directory = directory / "lifecycle_inference_native"

            if native_directory.is_dir():
                artifacts["native_inference_directory"] = str(native_directory)

            timeline = build_dashboard_timeline(
                inference_report=inference_report,
                timezone_name=profile["timezone"],
                as_of=datetime.now(UTC),
            )

            timeline_path = directory / "dashboard_timeline.json"

            write_report(
                timeline_path,
                timeline,
            )

            artifacts["dashboard_timeline"] = str(timeline_path)

            if inference_report["blockers"]:
                status = "COMPLETED_INFERENCE_BLOCKED"

            elif timeline["available_forecast_count"]:
                status = "COMPLETED_WITH_ACTIVE_FORECASTS"

            else:
                status = "COMPLETED_NO_ACTIVE_FORECASTS"

        except Exception as error:
            status = "FAILED"

            error_message = f"{type(error).__name__}: {error}"

        completed = datetime.now(UTC)

        successful = status in (
            "COMPLETED_WITH_ACTIVE_FORECASTS",
            "COMPLETED_NO_ACTIVE_FORECASTS",
        )

        report_path = directory / "cycle_report.json"

        pointer_path = root / (f"latest_{source.lower()}.json")

        report = {
            "pipeline_version": PIPELINE_VERSION,
            "run_id": directory.name,
            "status": status,
            "source_origin": source,
            "timezone": profile["timezone"],
            "started_at": started.isoformat(),
            "completed_at": completed.isoformat(),
            "duration_seconds": (completed - started).total_seconds(),
            "configuration": config.model_dump(mode="json"),
            "integration_profile_sha256": (canonical_sha256(profile)),
            "run_directory": str(directory),
            "cycle_report_path": str(report_path),
            "latest_reference_path": str(pointer_path),
            "stages": stages,
            "completed_stage_count": sum(stage["status"] == "COMPLETED" for stage in stages),
            "failed_stage_count": sum(stage["status"] == "FAILED" for stage in stages),
            "artifacts": artifacts,
            "error": error_message,
            "sensor_snapshot_status": (
                sensor_snapshot.get("status") if sensor_snapshot is not None else None
            ),
            "cross_sensor_snapshot_status": (
                cross_snapshot.get("cross_sensor_status") if cross_snapshot is not None else None
            ),
            "threshold_learning_status": (
                threshold_report["status"] if threshold_report is not None else None
            ),
            "learned_threshold_sensor_count": (
                threshold_report.get(
                    "learned_sensor_count",
                    0,
                )
                if threshold_report is not None
                else 0
            ),
            "linked_threshold_report_sha256": (
                threshold_report["threshold_report_sha256"]
                if successful and threshold_report is not None
                else None
            ),
            "lifecycle_inference_status": (
                inference_report["status"] if inference_report is not None else None
            ),
            "active_forecast_count": (
                timeline["available_forecast_count"] if timeline is not None else 0
            ),
            "challenger_forecast_count": (
                inference_report["challenger_forecast_count"] if inference_report is not None else 0
            ),
            "maximum_available_horizon_seconds": (
                timeline["maximum_available_horizon_seconds"] if timeline is not None else None
            ),
            "dashboard_timeline_sha256": (
                timeline["timeline_sha256"] if timeline is not None else None
            ),
            "eligible_for_latest_publication": (successful),
            "local_model_trust_granted": (trust_local_models),
            "ledger_recording_requested": (record_development_forecasts),
            "reconciliation_performed": False,
            "uncertainty_calibration_performed": False,
            "threshold_comparisons_performed": False,
            "adaptive_retraining_performed": False,
            "lifecycle_replacement_performed": False,
            "continuous_scheduler_started": False,
            "dynamic_horizon_enabled": True,
            "automatic_warning_authorized": False,
            "production_approval": False,
        }

        report["cycle_report_sha256"] = canonical_sha256(report)

        write_report(
            report_path,
            report,
        )

        if successful:
            pointer = {
                "reference_version": "1.0.0",
                "source_origin": source,
                "run_id": directory.name,
                "cycle_status": status,
                "completed_at": (completed.isoformat()),
                "cycle_report_path": str(report_path),
                "cycle_report_sha256": (report["cycle_report_sha256"]),
                "dashboard_timeline_path": (artifacts["dashboard_timeline"]),
                "dashboard_timeline_sha256": (timeline["timeline_sha256"]),
                "production_approval": False,
            }

            pointer["reference_sha256"] = canonical_sha256(pointer)

            atomic_write_json(
                pointer_path,
                pointer,
            )

        return report


def main() -> None:
    """Execute one autonomous C3 forecasting cycle."""

    parser = argparse.ArgumentParser(
        description=("Run one autonomous GeoNex C3 development forecasting cycle")
    )

    parser.add_argument(
        "--profile",
        default=str(DEFAULT_PROFILE_PATH),
    )

    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
    )

    parser.add_argument("--run-root")

    parser.add_argument(
        "--trust-local-models",
        action="store_true",
    )

    parser.add_argument(
        "--record-development-forecasts",
        action="store_true",
    )

    args = parser.parse_args()

    report = run_autonomous_cycle(
        profile=load_json(args.profile),
        config=(load_autonomous_pipeline_config(args.config)),
        run_root=args.run_root,
        trust_local_models=(args.trust_local_models),
        record_development_forecasts=(args.record_development_forecasts),
    )

    fields = (
        "pipeline_version",
        "run_id",
        "status",
        "source_origin",
        "duration_seconds",
        "completed_stage_count",
        "failed_stage_count",
        "sensor_snapshot_status",
        "cross_sensor_snapshot_status",
        "threshold_learning_status",
        "learned_threshold_sensor_count",
        "lifecycle_inference_status",
        "active_forecast_count",
        "challenger_forecast_count",
        "maximum_available_horizon_seconds",
        "eligible_for_latest_publication",
        "production_approval",
        "error",
        "cycle_report_sha256",
    )

    print(
        json.dumps(
            {field: report[field] for field in fields},
            indent=4,
        )
    )

    print(f"Cycle report: {report['cycle_report_path']}")

    if report["status"] == "FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
