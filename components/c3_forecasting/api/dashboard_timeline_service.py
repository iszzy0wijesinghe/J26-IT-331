"""Verified dynamic forecast timeline access for the GeoNex C3 dashboard."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from components.c3_forecasting.api.dashboard_service import (
    DEFAULT_CONFIG_PATH,
    DashboardConfig,
    DashboardIntegrityError,
    load_dashboard_config,
    load_verified_dashboard_publication,
    parse_timestamp,
)
from components.c3_forecasting.autonomous_scheduler import (
    DEFAULT_PROFILE_PATH,
    load_scheduler_profile,
    resolve_project_path,
)
from components.c3_forecasting.model_lifecycle_manager import (
    verify_checksum,
)

TIMELINE_SERVICE_VERSION = "c3-dashboard-timeline-service-1.0.0"

SUPPORTED_TIMELINE_VERSION = "autonomous-dashboard-timeline-1.0.0"


def validate_numeric_value(
    value: object,
) -> float:
    """Validate an environmental prediction or development score."""

    if (
        isinstance(value, bool)
        or not isinstance(
            value,
            (int, float),
        )
        or not math.isfinite(value)
    ):
        raise ValueError("Invalid forecast numeric value.")

    return float(value)


def validate_count(
    value: object,
) -> int:
    """Validate a non-negative integer count."""

    if type(value) is not int or value < 0:
        raise ValueError("Invalid forecast count.")

    return value


def validate_identifier(
    value: object,
) -> str:
    """Validate a non-empty forecast identifier."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError("Invalid forecast identifier.")

    return value


def serialize_forecast_point(
    *,
    point: dict,
    forecast_origin: datetime,
    timezone: ZoneInfo,
    publication_as_of: datetime,
    dashboard_as_of: datetime,
) -> dict:
    """Validate and expose a published dashboard forecast point."""

    verify_checksum(
        point,
        "timeline_point_sha256",
    )

    if point.get("role") != "ACTIVE":
        raise ValueError("Non-active forecast rejected.")

    if point.get("production_approval") is not False:
        raise ValueError("Unexpected forecast production approval.")

    if point.get("risk_classification_available") is not False:
        raise ValueError("Unexpected risk classification.")

    kind = point["kind"]

    if kind not in {
        "ENVIRONMENTAL",
        "LANDSLIDE",
    }:
        raise ValueError("Unknown forecast kind.")

    point_origin = parse_timestamp(point["forecast_origin"])

    if point_origin != forecast_origin:
        raise ValueError("Forecast origin mismatch.")

    target_at = parse_timestamp(point["target_at"])

    horizon_seconds = point["horizon_seconds"]

    if type(horizon_seconds) is not int or horizon_seconds <= 0:
        raise ValueError("Invalid forecast horizon.")

    expected_target = forecast_origin + timedelta(seconds=horizon_seconds)

    if target_at != expected_target:
        raise ValueError("Forecast target and horizon mismatch.")

    if target_at <= publication_as_of:
        raise ValueError("Expired forecast was included in the published timeline.")

    local_target = target_at.astimezone(timezone)

    local_date = local_target.date().isoformat()

    if point.get("target_local_date") != local_date:
        raise ValueError("Forecast local date mismatch.")

    if parse_timestamp(point["local_target_at"]) != target_at:
        raise ValueError("Forecast local timestamp mismatch.")

    zone_id = validate_identifier(point["zone_id"])

    slot_id = validate_identifier(point["slot_id"])

    candidate_id = validate_identifier(point["candidate_id"])

    remaining_seconds = max(
        0.0,
        (target_at - dashboard_as_of).total_seconds(),
    )

    result = {
        "kind": kind,
        "role": "ACTIVE",
        "slot_id": slot_id,
        "candidate_id": candidate_id,
        "zone_id": zone_id,
        "sensor_instance_id": None,
        "forecast_origin": (forecast_origin.isoformat()),
        "target_at": target_at.isoformat(),
        "local_target_at": (local_target.isoformat()),
        "target_local_date": local_date,
        "horizon_seconds": horizon_seconds,
        "remaining_seconds": round(
            remaining_seconds,
            3,
        ),
        "target_expired": (target_at <= dashboard_as_of),
        "predicted_value": None,
        "canonical_unit": None,
        "family": None,
        "landslide_development_score": None,
        "field_probability_verified": False,
        "risk_classification_available": False,
        "uncertainty_interval": None,
        "uncertainty_available": False,
        "threshold_comparison": None,
        "threshold_comparison_available": False,
        "production_approval": False,
    }

    if kind == "ENVIRONMENTAL":
        result.update(
            {
                "sensor_instance_id": (validate_identifier(point["sensor_instance_id"])),
                "predicted_value": (validate_numeric_value(point["predicted_value"])),
                "canonical_unit": (validate_identifier(point["canonical_unit"])),
                "family": (validate_identifier(point["family"])),
            }
        )

        if point.get("landslide_development_score") is not None:
            raise ValueError("Environmental forecast contains an unexpected landslide score.")

    else:
        if point.get("field_probability_verified") is not False:
            raise ValueError("Unexpected verified field probability.")

        score = validate_numeric_value(point["landslide_development_score"])

        if not 0 <= score <= 1:
            raise ValueError("Invalid landslide development score.")

        for field in (
            "predicted_value",
            "canonical_unit",
            "family",
        ):
            if point.get(field) is not None:
                raise ValueError("Landslide forecast contains unexpected environmental fields.")

        result["landslide_development_score"] = score

    return result


def group_forecasts_by_date(
    points: list[dict],
) -> list[dict]:
    """Group still-current forecasts by their exact local target date."""

    by_date = {}

    for point in points:
        local_date = point["target_local_date"]

        by_date.setdefault(
            local_date,
            [],
        ).append(point)

    days = []

    for local_date, date_points in sorted(by_date.items()):
        ordered = sorted(
            date_points,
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

    return days


def build_zone_capabilities(
    points: list[dict],
) -> list[dict]:
    """Derive current horizon capability for each forecasting target."""

    grouped = {}

    for point in points:
        zone_id = point["zone_id"]

        target = (
            point["kind"],
            point["sensor_instance_id"] or "",
        )

        grouped.setdefault(
            zone_id,
            {},
        ).setdefault(
            target,
            set(),
        ).add(point["horizon_seconds"])

    capabilities = []

    for zone_id, targets in sorted(grouped.items()):
        target_reports = []

        for target, horizons in sorted(targets.items()):
            target_reports.append(
                {
                    "kind": target[0],
                    "sensor_instance_id": (target[1] or None),
                    "available_horizons_seconds": (sorted(horizons)),
                    "maximum_available_horizon_seconds": (max(horizons)),
                }
            )

        capabilities.append(
            {
                "zone_id": zone_id,
                "targets": target_reports,
            }
        )

    return capabilities


def empty_dashboard_timeline(
    *,
    source_origin: str,
    config: DashboardConfig,
    as_of: datetime,
) -> dict:
    """Represent the absence of published forecast evidence."""

    return {
        "service_version": TIMELINE_SERVICE_VERSION,
        "policy_version": config.policy_version,
        "source_origin": source_origin,
        "dashboard_as_of": as_of.isoformat(),
        "status": "NO_PUBLISHED_FORECAST_CYCLE",
        "publication_verified": False,
        "forecast_freshness": "UNAVAILABLE",
        "forecast_age_seconds": None,
        "maximum_forecast_age_seconds": (config.maximum_forecast_age_seconds),
        "run_id": None,
        "forecast_origin": None,
        "published_at": None,
        "timezone": None,
        "published_forecast_count": None,
        "expired_since_publication_count": 0,
        "suppressed_stale_forecast_count": 0,
        "available_forecast_count": 0,
        "environmental_forecast_count": 0,
        "landslide_forecast_count": 0,
        "zone_count": 0,
        "day_count": 0,
        "available_horizons_seconds": [],
        "maximum_available_horizon_seconds": None,
        "maximum_remaining_seconds": None,
        "timeline_start_at": None,
        "timeline_end_at": None,
        "zone_capabilities": [],
        "days": [],
        "current_time_filter_applied": False,
        "dynamic_horizon_enabled": True,
        "continuous_coverage_verified": False,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "field_probability_verified": False,
        "threshold_comparisons_performed": False,
        "uncertainty_calibration_performed": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def build_current_dashboard_timeline(
    *,
    live_snapshot_root: Path,
    source_origin: str,
    config: DashboardConfig,
    as_of: datetime | None = None,
) -> dict:
    """Build a current-time-filtered timeline from published evidence."""

    if as_of is not None:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("Dashboard timestamp must be timezone-aware.")

        as_of = as_of.astimezone(UTC)

    publication = load_verified_dashboard_publication(
        live_snapshot_root=live_snapshot_root,
        source_origin=source_origin,
    )

    if as_of is None:
        as_of = datetime.now(UTC)

    result = empty_dashboard_timeline(
        source_origin=source_origin,
        config=config,
        as_of=as_of,
    )

    if publication is None:
        return result

    reference, _, timeline = publication

    try:
        if timeline.get("timeline_version") != SUPPORTED_TIMELINE_VERSION:
            raise ValueError("Unsupported dashboard timeline version.")

        if timeline.get("dynamic_horizon_enabled") is not True:
            raise ValueError("Unexpected fixed forecasting horizon.")

        for flag in (
            "challenger_forecasts_included",
            "continuous_coverage_verified",
            "interpolation_performed",
            "extrapolation_performed",
            "threshold_comparisons_performed",
            "uncertainty_calibration_performed",
            "automatic_warning_authorized",
            "production_approval",
        ):
            if timeline.get(flag) is not False:
                raise ValueError(f"Unexpected timeline flag: {flag}")

        forecast_origin = parse_timestamp(timeline["forecast_origin"])

        publication_as_of = parse_timestamp(timeline["timeline_as_of"])

        published_at = parse_timestamp(reference["completed_at"])

        if not (forecast_origin <= publication_as_of <= published_at <= as_of):
            raise ValueError("Invalid timeline timestamp order.")

        timezone_name = timeline["timezone"]

        timezone = ZoneInfo(timezone_name)

        forecast_age = (as_of - forecast_origin).total_seconds()

        stale = forecast_age > config.maximum_forecast_age_seconds

        published_days = timeline["days"]

        if not isinstance(
            published_days,
            list,
        ):
            raise ValueError("Invalid published timeline days.")

        if len(published_days) != validate_count(timeline["day_count"]):
            raise ValueError("Published timeline day count mismatch.")

        published_points = []

        seen_slots = set()

        seen_dates = set()

        for day in published_days:
            local_date = day["local_date"]

            if local_date in seen_dates:
                raise ValueError("Duplicate published forecast day.")

            seen_dates.add(local_date)

            day_points = day["forecast_points"]

            if not isinstance(
                day_points,
                list,
            ):
                raise ValueError("Invalid published forecast points.")

            if not day_points or len(day_points) != validate_count(day["forecast_point_count"]):
                raise ValueError("Published forecast point count mismatch.")

            if day.get("daily_landslide_probability") is not None:
                raise ValueError("Unexpected daily landslide probability.")

            environmental_count = 0

            landslide_count = 0

            for point in day_points:
                serialized = serialize_forecast_point(
                    point=point,
                    forecast_origin=forecast_origin,
                    timezone=timezone,
                    publication_as_of=publication_as_of,
                    dashboard_as_of=as_of,
                )

                slot = serialized["slot_id"]

                if slot in seen_slots:
                    raise ValueError("Duplicate active forecast slot.")

                seen_slots.add(slot)

                if serialized["target_local_date"] != local_date:
                    raise ValueError("Forecast assigned to wrong day.")

                if serialized["kind"] == "ENVIRONMENTAL":
                    environmental_count += 1

                else:
                    landslide_count += 1

                published_points.append(serialized)

            if environmental_count != validate_count(
                day["environmental_point_count"]
            ) or landslide_count != validate_count(day["landslide_point_count"]):
                raise ValueError("Forecast kind count mismatch.")

        published_count = validate_count(timeline["available_forecast_count"])

        if len(published_points) != published_count:
            raise ValueError("Published forecast count mismatch.")

        expired_at_publication = validate_count(timeline["expired_forecast_count"])

        input_count = validate_count(timeline["input_active_forecast_count"])

        if input_count != published_count + expired_at_publication:
            raise ValueError("Input active forecast count mismatch.")

        published_horizons = sorted({point["horizon_seconds"] for point in published_points})

        if timeline["available_horizons_seconds"] != published_horizons:
            raise ValueError("Published horizon collection mismatch.")

        expected_maximum = max(published_horizons) if published_horizons else None

        if timeline["maximum_available_horizon_seconds"] != expected_maximum:
            raise ValueError("Published maximum horizon mismatch.")

        published_zones = {point["zone_id"] for point in published_points}

        if len(published_zones) != validate_count(timeline["zone_count"]):
            raise ValueError("Published zone count mismatch.")

        future_points = [point for point in published_points if not point["target_expired"]]

        expired_count = published_count - len(future_points)

        suppressed_count = len(future_points) if stale else 0

        current_points = [] if stale else future_points

        current_horizons = sorted({point["horizon_seconds"] for point in current_points})

        if stale:
            status = "STALE_PUBLICATION"

        elif current_points:
            status = "CURRENT_DEVELOPMENT_FORECASTS_AVAILABLE"

        elif published_count:
            status = "ALL_PUBLISHED_TARGETS_EXPIRED"

        else:
            status = "NO_ACTIVE_FORECASTS"

        days = group_forecasts_by_date(current_points)

        zone_capabilities = build_zone_capabilities(current_points)

        result.update(
            {
                "status": status,
                "publication_verified": True,
                "forecast_freshness": ("STALE" if stale else "FRESH"),
                "forecast_age_seconds": round(
                    forecast_age,
                    3,
                ),
                "run_id": reference["run_id"],
                "forecast_origin": (forecast_origin.isoformat()),
                "published_at": (published_at.isoformat()),
                "timezone": timezone_name,
                "published_forecast_count": (published_count),
                "expired_since_publication_count": (expired_count),
                "suppressed_stale_forecast_count": (suppressed_count),
                "available_forecast_count": len(current_points),
                "environmental_forecast_count": sum(
                    point["kind"] == "ENVIRONMENTAL" for point in current_points
                ),
                "landslide_forecast_count": sum(
                    point["kind"] == "LANDSLIDE" for point in current_points
                ),
                "zone_count": len(zone_capabilities),
                "day_count": len(days),
                "available_horizons_seconds": (current_horizons),
                "maximum_available_horizon_seconds": (
                    max(current_horizons) if current_horizons else None
                ),
                "maximum_remaining_seconds": (
                    max(point["remaining_seconds"] for point in current_points)
                    if current_points
                    else None
                ),
                "timeline_start_at": (
                    min(point["target_at"] for point in current_points) if current_points else None
                ),
                "timeline_end_at": (
                    max(point["target_at"] for point in current_points) if current_points else None
                ),
                "zone_capabilities": (zone_capabilities),
                "days": days,
                "current_time_filter_applied": True,
            }
        )

        return result

    except (
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
    ) as error:
        raise DashboardIntegrityError(
            "Unable to verify the C3 dashboard forecast timeline."
        ) from error


def get_dashboard_timeline(
    *,
    profile_path: Path = DEFAULT_PROFILE_PATH,
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> dict:
    """Read the current timeline using the integration profile."""

    profile = load_scheduler_profile(profile_path)

    config = load_dashboard_config(config_path)

    live_snapshot_root = resolve_project_path(profile["storage_paths"]["live_snapshots"])

    return build_current_dashboard_timeline(
        live_snapshot_root=live_snapshot_root,
        source_origin=profile["source_origin"],
        config=config,
    )
