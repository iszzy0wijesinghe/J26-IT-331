"""Verified read-only dashboard data access for GeoNex C3."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting.autonomous_scheduler import (
    DEFAULT_PROFILE_PATH,
    load_scheduler_profile,
    resolve_project_path,
)
from components.c3_forecasting.model_lifecycle_manager import (
    load_json,
    verify_checksum,
)

DASHBOARD_VERSION = "c3-dashboard-service-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("dashboard_config.json")


class DashboardIntegrityError(RuntimeError):
    """Persisted forecasting evidence could not be verified."""


class DashboardConfig(BaseModel):
    """Dashboard report freshness policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )

    policy_version: str = Field(
        min_length=1,
    )

    maximum_forecast_age_seconds: int = Field(
        gt=0,
    )


def load_dashboard_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> DashboardConfig:
    """Load the dashboard configuration."""

    return DashboardConfig.model_validate(load_json(Path(path)))


def parse_timestamp(
    value: str,
) -> datetime:
    """Validate and normalize a report timestamp."""

    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string.")

    timestamp = datetime.fromisoformat(
        value.replace(
            "Z",
            "+00:00",
        )
    )

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware.")

    return timestamp.astimezone(UTC)


def validate_source_origin(
    source_origin: str,
) -> None:
    """Validate a source-scoped report identifier."""

    if not isinstance(source_origin, str) or not re.fullmatch(
        r"[A-Za-z0-9_]+",
        source_origin,
    ):
        raise ValueError("Invalid source origin.")


def resolve_report_path(
    *,
    run_root: Path,
    run_id: str,
    filename: str,
    recorded_path: str,
) -> Path:
    """Validate a file referenced by a published forecasting cycle."""

    if not isinstance(run_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]+",
        run_id,
    ):
        raise ValueError("Invalid forecasting run identifier.")

    if not isinstance(recorded_path, str) or not recorded_path:
        raise ValueError("Missing recorded report path.")

    run_root = run_root.resolve()

    expected_path = run_root / run_id / filename

    supplied_path = Path(recorded_path)

    if not supplied_path.is_absolute():
        raise ValueError("Recorded report path must be absolute.")

    if (
        expected_path.is_symlink()
        or expected_path.parent.is_symlink()
        or supplied_path.is_symlink()
    ):
        raise ValueError("Report symlink rejected.")

    resolved_path = supplied_path.resolve()

    if not resolved_path.is_relative_to(run_root):
        raise ValueError("Report is outside the forecasting run directory.")

    if resolved_path != expected_path.resolve():
        raise ValueError("Unexpected forecasting report path.")

    if not resolved_path.is_file():
        raise FileNotFoundError("Referenced forecasting report is unavailable.")

    return resolved_path


def load_verified_dashboard_publication(
    *,
    live_snapshot_root: Path,
    source_origin: str,
) -> tuple[dict, dict, dict] | None:
    """Read and verify the latest published forecasting evidence."""

    validate_source_origin(source_origin)

    run_root = live_snapshot_root.resolve() / "autonomous_runs"

    reference_path = run_root / f"latest_{source_origin.lower()}.json"

    try:
        if run_root.is_symlink() or reference_path.is_symlink():
            raise ValueError("Publication symlink rejected.")

        if not reference_path.exists():
            return None

        reference = load_json(reference_path)

        verify_checksum(
            reference,
            "reference_sha256",
        )

        if reference.get("reference_version") != "1.0.0":
            raise ValueError("Unsupported reference version.")

        if reference.get("source_origin") != source_origin:
            raise ValueError("Publication source mismatch.")

        if reference.get("production_approval") is not False:
            raise ValueError("Unexpected production approval.")

        run_id = reference["run_id"]

        cycle_path = resolve_report_path(
            run_root=run_root,
            run_id=run_id,
            filename="cycle_report.json",
            recorded_path=reference["cycle_report_path"],
        )

        timeline_path = resolve_report_path(
            run_root=run_root,
            run_id=run_id,
            filename="dashboard_timeline.json",
            recorded_path=reference["dashboard_timeline_path"],
        )

        cycle = load_json(cycle_path)

        timeline = load_json(timeline_path)

        verify_checksum(
            cycle,
            "cycle_report_sha256",
        )

        verify_checksum(
            timeline,
            "timeline_sha256",
        )

        if cycle["cycle_report_sha256"] != reference["cycle_report_sha256"]:
            raise ValueError("Cycle reference checksum mismatch.")

        if timeline["timeline_sha256"] != reference["dashboard_timeline_sha256"]:
            raise ValueError("Timeline reference checksum mismatch.")

        if cycle.get("run_id") != run_id:
            raise ValueError("Forecasting cycle identity mismatch.")

        if (
            cycle.get("source_origin") != source_origin
            or timeline.get("source_origin") != source_origin
        ):
            raise ValueError("Forecasting report source mismatch.")

        if (
            cycle.get("production_approval") is not False
            or timeline.get("production_approval") is not False
        ):
            raise ValueError("Unexpected forecasting production approval.")

        if cycle.get("eligible_for_latest_publication") is not True:
            raise ValueError("Forecasting cycle was not eligible for publication.")

        if cycle.get("error") is not None:
            raise ValueError("Published forecasting cycle has errors.")

        if reference.get("cycle_status") != cycle.get("status"):
            raise ValueError("Forecasting cycle status mismatch.")

        if not str(cycle.get("status", "")).startswith("COMPLETED"):
            raise ValueError("Forecasting cycle did not complete.")

        reference_completed_at = parse_timestamp(reference["completed_at"])

        cycle_completed_at = parse_timestamp(cycle["completed_at"])

        if reference_completed_at != cycle_completed_at:
            raise ValueError("Publication completion timestamp mismatch.")

        return reference, cycle, timeline

    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as error:
        raise DashboardIntegrityError(
            "Unable to verify the latest C3 dashboard publication."
        ) from error


def empty_dashboard_overview(
    *,
    source_origin: str,
    as_of: datetime,
    config: DashboardConfig,
) -> dict:
    """Represent a dashboard with no published forecasting cycle."""

    return {
        "dashboard_version": DASHBOARD_VERSION,
        "policy_version": config.policy_version,
        "source_origin": source_origin,
        "dashboard_as_of": as_of.isoformat(),
        "status": "NO_PUBLISHED_FORECAST_CYCLE",
        "publication_verified": False,
        "forecast_freshness": "UNAVAILABLE",
        "forecast_age_seconds": None,
        "maximum_forecast_age_seconds": (config.maximum_forecast_age_seconds),
        "run_id": None,
        "cycle_status": None,
        "timeline_status": None,
        "forecast_origin": None,
        "published_at": None,
        "timezone": None,
        "published_available_forecast_count": None,
        "published_day_count": None,
        "published_zone_count": None,
        "published_horizons_seconds": [],
        "maximum_published_horizon_seconds": None,
        "sensor_snapshot_status": None,
        "cross_sensor_snapshot_status": None,
        "threshold_learning_status": None,
        "lifecycle_inference_status": None,
        "dynamic_horizon_enabled": True,
        "current_forecast_validity_verified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def build_dashboard_overview(
    *,
    live_snapshot_root: Path,
    source_origin: str,
    config: DashboardConfig,
    as_of: datetime | None = None,
) -> dict:
    """Build a lightweight dashboard summary from verified reports."""

    if as_of is None:
        as_of = datetime.now(UTC)

    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Dashboard timestamp must be timezone-aware.")

    as_of = as_of.astimezone(UTC)

    publication = load_verified_dashboard_publication(
        live_snapshot_root=live_snapshot_root,
        source_origin=source_origin,
    )

    overview = empty_dashboard_overview(
        source_origin=source_origin,
        as_of=as_of,
        config=config,
    )

    if publication is None:
        return overview

    reference, cycle, timeline = publication

    try:
        forecast_origin = parse_timestamp(timeline["forecast_origin"])

        timeline_as_of = parse_timestamp(timeline["timeline_as_of"])

        published_at = parse_timestamp(reference["completed_at"])

        if not (forecast_origin <= timeline_as_of <= published_at <= as_of):
            raise ValueError("Invalid forecasting timestamp order.")

        forecast_age = (as_of - forecast_origin).total_seconds()

        available_count = timeline["available_forecast_count"]

        day_count = timeline["day_count"]

        zone_count = timeline["zone_count"]

        for count in (
            available_count,
            day_count,
            zone_count,
        ):
            if type(count) is not int or count < 0:
                raise ValueError("Invalid published forecast count.")

        horizons = timeline["available_horizons_seconds"]

        if not isinstance(
            horizons,
            list,
        ):
            raise ValueError("Invalid forecast horizon collection.")

        if any(type(horizon) is not int or horizon <= 0 for horizon in horizons):
            raise ValueError("Invalid published forecast horizon.")

        if len(horizons) != len(set(horizons)):
            raise ValueError("Duplicate published forecast horizon.")

        horizons = sorted(horizons)

        maximum_horizon = timeline["maximum_available_horizon_seconds"]

        expected_maximum = max(horizons) if horizons else None

        if maximum_horizon is not None:
            if type(maximum_horizon) is not int:
                raise ValueError("Invalid maximum forecast horizon.")

        if maximum_horizon != expected_maximum:
            raise ValueError("Maximum forecast horizon mismatch.")

        if available_count == 0 and horizons:
            raise ValueError("Empty timeline contains available horizons.")

        if available_count > 0 and not horizons:
            raise ValueError("Available forecasts have no horizons.")

        if timeline.get("dynamic_horizon_enabled") is not True:
            raise ValueError("Unexpected fixed forecast horizon.")

        stale = forecast_age > config.maximum_forecast_age_seconds

        if stale:
            status = "STALE_PUBLICATION"

        elif available_count == 0:
            status = "NO_ACTIVE_FORECASTS"

        else:
            status = "FORECAST_PUBLICATION_AVAILABLE"

        overview.update(
            {
                "status": status,
                "publication_verified": True,
                "forecast_freshness": ("STALE" if stale else "FRESH"),
                "forecast_age_seconds": round(
                    forecast_age,
                    3,
                ),
                "run_id": reference["run_id"],
                "cycle_status": cycle["status"],
                "timeline_status": timeline["status"],
                "forecast_origin": (forecast_origin.isoformat()),
                "published_at": (published_at.isoformat()),
                "timezone": timeline["timezone"],
                "published_available_forecast_count": (available_count),
                "published_day_count": day_count,
                "published_zone_count": zone_count,
                "published_horizons_seconds": (horizons),
                "maximum_published_horizon_seconds": (maximum_horizon),
                "sensor_snapshot_status": cycle.get("sensor_snapshot_status"),
                "cross_sensor_snapshot_status": cycle.get("cross_sensor_snapshot_status"),
                "threshold_learning_status": cycle.get("threshold_learning_status"),
                "lifecycle_inference_status": cycle.get("lifecycle_inference_status"),
            }
        )

        return overview

    except (
        ValueError,
        TypeError,
        KeyError,
    ) as error:
        raise DashboardIntegrityError("Invalid dashboard timeline content.") from error


def get_dashboard_overview(
    *,
    profile_path: Path = DEFAULT_PROFILE_PATH,
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> dict:
    """Build the dashboard overview using the integration profile."""

    profile = load_scheduler_profile(profile_path)

    config = load_dashboard_config(config_path)

    live_snapshot_root = resolve_project_path(profile["storage_paths"]["live_snapshots"])

    return build_dashboard_overview(
        live_snapshot_root=live_snapshot_root,
        source_origin=profile["source_origin"],
        config=config,
    )
