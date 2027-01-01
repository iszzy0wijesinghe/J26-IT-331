"""Read-only sensor readiness reporting for the GeoNex C3 dashboard."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.api.dashboard_service import (
    DEFAULT_CONFIG_PATH,
    DashboardConfig,
    DashboardIntegrityError,
    load_dashboard_config,
    load_verified_dashboard_publication,
    parse_timestamp,
    resolve_report_path,
)
from components.c3_forecasting.autonomous_scheduler import (
    DEFAULT_PROFILE_PATH,
    load_scheduler_profile,
    resolve_project_path,
)
from components.c3_forecasting.live_snapshot_service import (
    load_verified_snapshot,
)

READINESS_SERVICE_VERSION = "c3-dashboard-readiness-service-1.0.0"

READINESS_COUNT_FIELDS = (
    "registered_sensor_count",
    "enabled_primary_sensor_count",
    "enabled_backup_sensor_count",
    "disabled_sensor_count",
    "ready_primary_sensor_count",
    "unready_primary_sensor_count",
    "ready_backup_sensor_count",
    "zone_count",
    "rejected_record_count",
    "excluded_future_count",
    "excluded_source_count",
    "duplicate_count",
    "conflict_count",
    "unknown_history_count",
)

SNAPSHOT_COUNT_FIELDS = (
    "selected_sensor_count",
    "generated_feature_row_count",
    "feature_issue_count",
    "total_available_features",
    "total_missing_features",
    "source_evidence_point_count",
)


def validate_readiness_count(
    value: object,
) -> int:
    """Validate a non-negative integer readiness count."""

    if type(value) is not int or value < 0:
        raise ValueError("Invalid sensor readiness count.")

    return value


def validate_snapshot_count(
    report: dict,
    field: str,
) -> int:
    """Read and validate an individual snapshot count."""

    return validate_readiness_count(report[field])


def empty_readiness_overview(
    *,
    source_origin: str,
    config: DashboardConfig,
    as_of: datetime,
) -> dict:
    """Represent the absence of published readiness evidence."""

    return {
        "service_version": READINESS_SERVICE_VERSION,
        "policy_version": config.policy_version,
        "source_origin": source_origin,
        "dashboard_as_of": as_of.isoformat(),
        "status": "NO_PUBLISHED_SENSOR_SNAPSHOT",
        "snapshot_verified": False,
        "snapshot_freshness": "UNAVAILABLE",
        "snapshot_age_seconds": None,
        "maximum_snapshot_age_seconds": (config.maximum_forecast_age_seconds),
        "run_id": None,
        "snapshot_forecast_origin": None,
        "history_start": None,
        "sensor_snapshot_status": None,
        "cross_sensor_snapshot_status": None,
        "readiness_status": None,
        "primary_sensor_ready_fraction": None,
        "any_primary_sensor_ready": None,
        "all_primary_sensors_ready": None,
        "current_sensor_readiness_verified": False,
        "cross_sensor_features_generated": None,
        "reporting_schedule_coverage_assessed": None,
        "full_feature_schema_validated": None,
        "model_compatibility_validated": None,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        **{field: None for field in READINESS_COUNT_FIELDS},
        **{field: None for field in SNAPSHOT_COUNT_FIELDS},
        "generated_zone_feature_row_count": None,
        "total_zone_available_features": None,
        "total_zone_missing_features": None,
    }


def load_readiness_snapshot_context(
    *,
    live_snapshot_root: Path,
    source_origin: str,
) -> tuple[dict, dict, dict, dict] | None:
    """Load sensor snapshots linked to the latest published timeline."""

    publication = load_verified_dashboard_publication(
        live_snapshot_root=live_snapshot_root,
        source_origin=source_origin,
    )

    if publication is None:
        return None

    reference, _, timeline = publication

    run_root = live_snapshot_root.resolve() / "autonomous_runs"

    run_id = reference["run_id"]

    run_directory = run_root / run_id

    try:
        sensor_path = resolve_report_path(
            run_root=run_root,
            run_id=run_id,
            filename="sensor_snapshot.json",
            recorded_path=str(run_directory / "sensor_snapshot.json"),
        )

        cross_path = resolve_report_path(
            run_root=run_root,
            run_id=run_id,
            filename="cross_sensor_snapshot.json",
            recorded_path=str(run_directory / "cross_sensor_snapshot.json"),
        )

        sensor_snapshot = load_verified_snapshot(sensor_path)

        cross_snapshot = load_verified_snapshot(cross_path)

        if cross_snapshot["snapshot_sha256"] != timeline["snapshot_sha256"]:
            raise ValueError("Timeline and cross-sensor snapshot checksum mismatch.")

        if cross_snapshot["parent_snapshot_sha256"] != sensor_snapshot["snapshot_sha256"]:
            raise ValueError("Cross-sensor parent snapshot checksum mismatch.")

        if sensor_snapshot.get("registry_sha256") != cross_snapshot.get("registry_sha256"):
            raise ValueError("Sensor registry checksum mismatch.")

        return (
            reference,
            timeline,
            sensor_snapshot,
            cross_snapshot,
        )

    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        raise DashboardIntegrityError("Unable to verify C3 sensor snapshot publication.") from error


def build_snapshot_readiness(
    *,
    reference: dict,
    timeline: dict,
    sensor_snapshot: dict,
    cross_snapshot: dict,
    source_origin: str,
    config: DashboardConfig,
    as_of: datetime,
) -> dict:
    """Build a readiness overview from integrity-verified snapshots."""

    try:
        for snapshot in (
            sensor_snapshot,
            cross_snapshot,
        ):
            if snapshot.get("source_origin") != source_origin:
                raise ValueError("Snapshot source mismatch.")

            if snapshot.get("production_approval") is not False:
                raise ValueError("Unexpected snapshot production approval.")

        if sensor_snapshot.get("snapshot_version") != "live-feature-snapshot-1.0.0":
            raise ValueError("Unsupported sensor snapshot version.")

        if cross_snapshot.get("snapshot_version") != "live-cross-sensor-snapshot-1.0.0":
            raise ValueError("Unsupported cross-sensor snapshot version.")

        origin = parse_timestamp(sensor_snapshot["forecast_origin"])

        cross_origin = parse_timestamp(cross_snapshot["forecast_origin"])

        timeline_origin = parse_timestamp(timeline["forecast_origin"])

        published_at = parse_timestamp(reference["completed_at"])

        history_start = parse_timestamp(sensor_snapshot["history_start"])

        if not (origin == cross_origin == timeline_origin):
            raise ValueError("Snapshot forecast origin mismatch.")

        if not (history_start <= origin <= published_at <= as_of):
            raise ValueError("Invalid readiness snapshot timestamp order.")

        readiness = sensor_snapshot["readiness"]

        if readiness.get("readiness_version") != "live-data-readiness-1.0.0":
            raise ValueError("Unsupported readiness report version.")

        if readiness.get("source_origin") != source_origin:
            raise ValueError("Readiness source mismatch.")

        if parse_timestamp(readiness["forecast_origin"]) != origin:
            raise ValueError("Readiness forecast origin mismatch.")

        if parse_timestamp(readiness["history_start"]) != history_start:
            raise ValueError("Readiness history start mismatch.")

        if readiness.get("production_approval") is not False:
            raise ValueError("Unexpected readiness authorization.")

        counts = {
            field: validate_snapshot_count(
                readiness,
                field,
            )
            for field in READINESS_COUNT_FIELDS
        }

        feature_counts = {
            field: validate_snapshot_count(
                sensor_snapshot,
                field,
            )
            for field in SNAPSHOT_COUNT_FIELDS
        }

        if counts["registered_sensor_count"] != validate_snapshot_count(
            sensor_snapshot,
            "registered_sensor_count",
        ):
            raise ValueError("Registered sensor count mismatch.")

        if counts["ready_primary_sensor_count"] != validate_snapshot_count(
            sensor_snapshot,
            "ready_primary_sensor_count",
        ):
            raise ValueError("Ready primary sensor count mismatch.")

        enabled_primary = counts["enabled_primary_sensor_count"]

        ready_primary = counts["ready_primary_sensor_count"]

        unready_primary = counts["unready_primary_sensor_count"]

        if ready_primary + unready_primary != enabled_primary:
            raise ValueError("Primary sensor readiness count mismatch.")

        if (
            enabled_primary
            + counts["enabled_backup_sensor_count"]
            + counts["disabled_sensor_count"]
            != counts["registered_sensor_count"]
        ):
            raise ValueError("Registered sensor category count mismatch.")

        if counts["ready_backup_sensor_count"] > counts["enabled_backup_sensor_count"]:
            raise ValueError("Backup readiness count mismatch.")

        expected_any_ready = ready_primary > 0

        expected_all_ready = enabled_primary > 0 and ready_primary == enabled_primary

        if readiness.get("any_primary_sensor_ready") is not expected_any_ready:
            raise ValueError("Primary sensor readiness flag mismatch.")

        if readiness.get("all_primary_sensors_ready") is not expected_all_ready:
            raise ValueError("All-primary-readiness flag mismatch.")

        ready_fraction = ready_primary / enabled_primary if enabled_primary else None

        age_seconds = (as_of - origin).total_seconds()

        stale = age_seconds > config.maximum_forecast_age_seconds

        result = empty_readiness_overview(
            source_origin=source_origin,
            config=config,
            as_of=as_of,
        )

        result.update(
            {
                "status": ("STALE_SENSOR_SNAPSHOT" if stale else readiness["status"]),
                "snapshot_verified": True,
                "snapshot_freshness": ("STALE" if stale else "FRESH"),
                "snapshot_age_seconds": round(
                    age_seconds,
                    3,
                ),
                "run_id": reference["run_id"],
                "snapshot_forecast_origin": (origin.isoformat()),
                "history_start": (history_start.isoformat()),
                "sensor_snapshot_status": (sensor_snapshot["status"]),
                "cross_sensor_snapshot_status": (cross_snapshot["cross_sensor_status"]),
                "readiness_status": (readiness["status"]),
                "primary_sensor_ready_fraction": (ready_fraction),
                "any_primary_sensor_ready": (expected_any_ready),
                "all_primary_sensors_ready": (expected_all_ready),
                "cross_sensor_features_generated": (
                    cross_snapshot["cross_sensor_features_generated"]
                ),
                "reporting_schedule_coverage_assessed": (
                    readiness["reporting_schedule_coverage_assessed"]
                ),
                "full_feature_schema_validated": (readiness["full_feature_schema_validated"]),
                "model_compatibility_validated": (readiness["model_compatibility_validated"]),
                "generated_zone_feature_row_count": (
                    validate_snapshot_count(
                        cross_snapshot,
                        "generated_zone_feature_row_count",
                    )
                ),
                "total_zone_available_features": (
                    validate_snapshot_count(
                        cross_snapshot,
                        "total_zone_available_features",
                    )
                ),
                "total_zone_missing_features": (
                    validate_snapshot_count(
                        cross_snapshot,
                        "total_zone_missing_features",
                    )
                ),
                **counts,
                **feature_counts,
            }
        )

        return result

    except (
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        raise DashboardIntegrityError("Invalid C3 sensor readiness evidence.") from error


def build_dashboard_readiness(
    *,
    live_snapshot_root: Path,
    source_origin: str,
    config: DashboardConfig,
    as_of: datetime | None = None,
) -> dict:
    """Read the latest verified sensor readiness overview."""

    if as_of is not None:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("Readiness timestamp must be timezone-aware.")

        as_of = as_of.astimezone(UTC)

    context = load_readiness_snapshot_context(
        live_snapshot_root=live_snapshot_root,
        source_origin=source_origin,
    )

    if as_of is None:
        as_of = datetime.now(UTC)

    if context is None:
        return empty_readiness_overview(
            source_origin=source_origin,
            config=config,
            as_of=as_of,
        )

    (
        reference,
        timeline,
        sensor_snapshot,
        cross_snapshot,
    ) = context

    return build_snapshot_readiness(
        reference=reference,
        timeline=timeline,
        sensor_snapshot=sensor_snapshot,
        cross_snapshot=cross_snapshot,
        source_origin=source_origin,
        config=config,
        as_of=as_of,
    )


def get_dashboard_readiness(
    *,
    profile_path: Path = DEFAULT_PROFILE_PATH,
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> dict:
    """Read sensor readiness using the integration profile."""

    profile = load_scheduler_profile(profile_path)

    config = load_dashboard_config(config_path)

    live_snapshot_root = resolve_project_path(profile["storage_paths"]["live_snapshots"])

    return build_dashboard_readiness(
        live_snapshot_root=live_snapshot_root,
        source_origin=profile["source_origin"],
        config=config,
    )
