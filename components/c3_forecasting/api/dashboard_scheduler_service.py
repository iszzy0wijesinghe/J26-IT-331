"""Read-only scheduler monitoring for the GeoNex C3 dashboard."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
    parse_timestamp,
    validate_source_origin,
)
from components.c3_forecasting.autonomous_scheduler import (
    DEFAULT_PROFILE_PATH,
    load_scheduler_profile,
    resolve_project_path,
)
from components.c3_forecasting.model_lifecycle_manager import (
    load_json,
    verify_checksum,
)

MONITOR_VERSION = "c3-dashboard-scheduler-monitor-1.0.0"

ALLOWED_STAGES = {
    "DATASET_REFRESH",
    "LEARNING",
    "ADAPTATION",
    "FORECASTING",
}

ALLOWED_STAGE_STATUSES = {
    "COMPLETED",
    "FAILED",
    "SKIPPED",
}


def find_latest_scheduler_directory(
    *,
    scheduler_root: Path,
    source_origin: str,
) -> Path | None:
    """Locate the latest source-scoped scheduler tick."""

    validate_source_origin(source_origin)

    if not scheduler_root.exists():
        return None

    if not scheduler_root.is_dir():
        raise ValueError("Scheduler storage is not a directory.")

    prefix = f"c3_scheduler_{source_origin.lower()}_"

    pattern = re.compile(re.escape(prefix) + r"\d{8}_\d{6}_\d{6}_[a-f0-9]{8}")

    latest = None

    for directory in scheduler_root.iterdir():
        if not pattern.fullmatch(directory.name):
            continue

        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Invalid scheduler run directory.")

        if latest is None or directory.name > latest.name:
            latest = directory

    return latest


def validate_duration(
    value: int | float,
) -> float:
    """Validate a persisted execution duration."""

    if (
        isinstance(value, bool)
        or not isinstance(
            value,
            (int, float),
        )
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError("Invalid scheduler execution duration.")

    return float(value)


def serialize_scheduler_stage(
    stage: dict,
) -> dict:
    """Expose only safe dashboard stage information."""

    stage_name = stage["stage"]

    status = stage["status"]

    if stage_name not in ALLOWED_STAGES:
        raise ValueError("Unknown scheduler stage.")

    if status not in ALLOWED_STAGE_STATUSES:
        raise ValueError("Unknown scheduler stage status.")

    duration = stage.get("duration_seconds")

    if duration is not None:
        duration = validate_duration(duration)

    return {
        "stage": stage_name,
        "status": status,
        "module_status": stage.get("module_status"),
        "started_at": stage.get("started_at"),
        "completed_at": stage.get("completed_at"),
        "duration_seconds": duration,
        "error_present": bool(stage.get("error")),
    }


def empty_scheduler_overview(
    *,
    source_origin: str,
    as_of: datetime,
) -> dict:
    """Represent unavailable scheduler evidence."""

    return {
        "monitor_version": MONITOR_VERSION,
        "source_origin": source_origin,
        "dashboard_as_of": as_of.isoformat(),
        "status": "NO_SCHEDULER_REPORTS",
        "publication_verified": False,
        "run_id": None,
        "execution_mode": None,
        "started_at": None,
        "completed_at": None,
        "report_age_seconds": None,
        "duration_seconds": None,
        "completed_stage_count": None,
        "failed_stage_count": None,
        "skipped_stage_count": None,
        "dataset_refresh_ready": None,
        "stop_required": None,
        "error_present": None,
        "scheduler_running": None,
        "stages": [],
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def build_scheduler_overview(
    *,
    live_snapshot_root: Path,
    source_origin: str,
    as_of: datetime | None = None,
) -> dict:
    """Build the latest verified scheduler monitoring response."""

    validate_source_origin(source_origin)

    if as_of is not None:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("Scheduler overview timestamp must be timezone-aware.")

        as_of = as_of.astimezone(UTC)

    scheduler_root = live_snapshot_root.resolve() / "autonomous_scheduler_runs"

    try:
        if scheduler_root.is_symlink():
            raise ValueError("Scheduler storage symlink rejected.")

        latest_directory = find_latest_scheduler_directory(
            scheduler_root=scheduler_root,
            source_origin=source_origin,
        )

        if latest_directory is None:
            return empty_scheduler_overview(
                source_origin=source_origin,
                as_of=(as_of or datetime.now(UTC)),
            )

        report_path = latest_directory / "scheduler_report.json"

        if report_path.is_symlink():
            raise ValueError("Scheduler report symlink rejected.")

        if not report_path.exists():
            overview = empty_scheduler_overview(
                source_origin=source_origin,
                as_of=(as_of or datetime.now(UTC)),
            )

            overview["status"] = "LATEST_TICK_NOT_PUBLISHED"

            overview["run_id"] = latest_directory.name

            return overview

        report = load_json(report_path)

        verify_checksum(
            report,
            "scheduler_report_sha256",
        )

        if report.get("scheduler_version") != "autonomous-scheduler-1.0.0":
            raise ValueError("Unsupported scheduler report version.")

        if report.get("run_id") != latest_directory.name:
            raise ValueError("Scheduler report identity mismatch.")

        if report.get("source_origin") != source_origin:
            raise ValueError("Scheduler source mismatch.")

        if (
            report.get("production_approval") is not False
            or report.get("automatic_warning_authorized") is not False
        ):
            raise ValueError("Unexpected scheduler authorization.")

        started_at = parse_timestamp(report["started_at"])

        completed_at = parse_timestamp(report["completed_at"])

        if as_of is None:
            as_of = datetime.now(UTC)

        if not (started_at <= completed_at <= as_of):
            raise ValueError("Invalid scheduler timestamp order.")

        stage_documents = report["stages"]

        if not isinstance(
            stage_documents,
            list,
        ):
            raise ValueError("Invalid scheduler stage collection.")

        stages = [serialize_scheduler_stage(stage) for stage in stage_documents]

        stage_names = [stage["stage"] for stage in stages]

        if len(stage_names) != len(set(stage_names)):
            raise ValueError("Duplicate scheduler stages.")

        counts = {
            "completed_stage_count": sum(stage["status"] == "COMPLETED" for stage in stages),
            "failed_stage_count": sum(stage["status"] == "FAILED" for stage in stages),
            "skipped_stage_count": sum(stage["status"] == "SKIPPED" for stage in stages),
        }

        for name, count in counts.items():
            recorded_count = report[name]

            if type(recorded_count) is not int or recorded_count != count:
                raise ValueError("Scheduler stage count mismatch.")

        overview = empty_scheduler_overview(
            source_origin=source_origin,
            as_of=as_of,
        )

        overview.update(
            {
                "status": report["status"],
                "publication_verified": True,
                "run_id": report["run_id"],
                "execution_mode": report["execution_mode"],
                "started_at": (started_at.isoformat()),
                "completed_at": (completed_at.isoformat()),
                "report_age_seconds": round(
                    (as_of - completed_at).total_seconds(),
                    3,
                ),
                "duration_seconds": (validate_duration(report["duration_seconds"])),
                "dataset_refresh_ready": report["dataset_refresh_ready"],
                "stop_required": report["stop_required"],
                "error_present": bool(
                    report.get("error") or any(stage["error_present"] for stage in stages)
                ),
                "stages": stages,
                **counts,
            }
        )

        return overview

    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
    ) as error:
        raise DashboardIntegrityError(
            "Unable to verify C3 scheduler monitoring evidence."
        ) from error


def get_scheduler_overview(
    *,
    profile_path: Path = DEFAULT_PROFILE_PATH,
) -> dict:
    """Read scheduler monitoring evidence using the integration profile."""

    profile = load_scheduler_profile(profile_path)

    live_snapshot_root = resolve_project_path(profile["storage_paths"]["live_snapshots"])

    return build_scheduler_overview(
        live_snapshot_root=live_snapshot_root,
        source_origin=profile["source_origin"],
    )
