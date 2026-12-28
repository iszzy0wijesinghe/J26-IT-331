"""Build a unified, date-wise C3 development forecasting timeline."""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
)

from components.c3_forecasting.environmental_forecast_outlook import (
    IDENTITY_FIELDS,
    OUTLOOK_VERSION,
)
from components.c3_forecasting.landslide_live_inference import (
    INFERENCE_VERSION,
)
from components.c3_forecasting.operational_forecast_ledger import (
    verify_document,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

TIMELINE_VERSION = "unified-forecast-timeline-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("unified_forecast_timeline_config.json")

ENVIRONMENTAL_AVAILABLE_STATUS = "ENVIRONMENTAL_COMPARISON_AVAILABLE"

LANDSLIDE_AVAILABLE_STATUS = "DEVELOPMENT_SCORE_AVAILABLE"

LANDSLIDE_TARGET_SEMANTICS = "EVENT_OCCURS_WITHIN_HALF_OPEN_FUTURE_WINDOW"


class UnifiedForecastTimelineConfig(BaseModel):
    """Configuration for the unified dashboard timeline."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = "1.0.0"

    timezone: str = "Asia/Colombo"

    maximum_forecast_age_seconds: StrictInt = Field(
        default=3600,
        gt=0,
    )

    @field_validator("timezone")
    @classmethod
    def validate_timezone(
        cls,
        value: str,
    ) -> str:
        """Require a valid IANA timezone."""

        try:
            ZoneInfo(value)

        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Invalid timezone: {value}") from exc

        return value


def load_unified_timeline_config(
    path: str | Path | None = None,
) -> UnifiedForecastTimelineConfig:
    """Load the independently configurable timeline policy."""

    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH

    return UnifiedForecastTimelineConfig.model_validate_json(
        config_path.read_text(
            encoding="utf-8-sig",
        )
    )


def utc_datetime(
    value: datetime,
) -> datetime:
    """Require and normalize a timezone-aware datetime."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required")

    return value.astimezone(UTC)


def require_text(
    value,
    field_name: str,
) -> str:
    """Require a non-empty string identity."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid identity: {field_name}")

    return value


def finite_number(
    value,
    field_name: str,
) -> float:
    """Require a real finite numeric value."""

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Invalid numeric value: {field_name}")

    return float(value)


def validate_horizon(
    value,
) -> int:
    """Support any positive integer forecast horizon."""

    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("Forecast horizon must be a positive integer")

    return value


def validate_score(
    value,
    field_name: str,
) -> float:
    """Validate a classifier score without interpreting field risk."""

    score = finite_number(
        value,
        field_name,
    )

    if not 0.0 <= score <= 1.0:
        raise ValueError(f"Score outside valid range: {field_name}")

    return score


def verify_parent_reports(
    *,
    environmental_report: dict,
    landslide_report: dict,
    as_of: datetime,
) -> datetime:
    """Validate the input documents and shared forecast identity."""

    verify_document(
        environmental_report,
        "outlook_report_sha256",
    )

    verify_document(
        landslide_report,
        "inference_report_sha256",
    )

    if environmental_report["outlook_version"] != OUTLOOK_VERSION:
        raise ValueError("Unsupported environmental outlook version")

    if landslide_report["inference_version"] != INFERENCE_VERSION:
        raise ValueError("Unsupported landslide inference version")

    for field in (
        "source_origin",
        "snapshot_sha256",
    ):
        expected = require_text(
            environmental_report[field],
            field,
        )

        if landslide_report[field] != expected:
            raise ValueError(f"Parent report identity mismatch: {field}")

    origin = parse_timestamp(environmental_report["forecast_origin"])

    landslide_origin = parse_timestamp(landslide_report["forecast_origin"])

    if landslide_origin != origin:
        raise ValueError("Parent forecast origin mismatch")

    if origin > as_of:
        raise ValueError("Forecast origin is in the future")

    for report, cutoff_field in (
        (
            environmental_report,
            "outlook_as_of",
        ),
        (
            landslide_report,
            "inference_as_of",
        ),
    ):
        cutoff = parse_timestamp(report[cutoff_field])

        if cutoff < origin:
            raise ValueError("Parent report cutoff precedes forecast origin")

        if cutoff > as_of:
            raise ValueError("Future parent report cannot be used")

        if report.get("production_approval") is not False:
            raise ValueError("Unsupported production report")

        if report.get("automatic_warning_authorized") is not False:
            raise ValueError("Unsupported automatic warning authorization")

    if landslide_report.get("field_probability_verified") is not False:
        raise ValueError("Unsupported field probability claim")

    return origin


def validate_forecast_identity(
    *,
    row: dict,
    parent: dict,
    origin: datetime,
) -> tuple[str, int, datetime]:
    """Validate a forecast's exact zone and temporal identity."""

    zone_id = require_text(
        row["zone_id"],
        "zone_id",
    )

    if row["source_origin"] != parent["source_origin"]:
        raise ValueError("Forecast row source mismatch")

    if parse_timestamp(row["forecast_origin"]) != origin:
        raise ValueError("Forecast row origin mismatch")

    horizon = validate_horizon(row["horizon_seconds"])

    target = parse_timestamp(row["target_at"])

    try:
        expected_target = origin + timedelta(seconds=horizon)

    except OverflowError as exc:
        raise ValueError("Forecast horizon exceeds datetime range") from exc

    if target != expected_target:
        raise ValueError("Forecast target does not match horizon")

    if row.get("production_approval") is not False:
        raise ValueError("Unsupported forecast production approval")

    return (
        zone_id,
        horizon,
        target,
    )


def availability_reasons(
    *,
    origin: datetime,
    target: datetime,
    as_of: datetime,
    config: UnifiedForecastTimelineConfig,
) -> list[str]:
    """Evaluate forecast freshness at the unified timeline cutoff."""

    reasons = []

    if target <= as_of:
        reasons.append("FORECAST_TARGET_ALREADY_REACHED")

    age_seconds = (as_of - origin).total_seconds()

    if age_seconds > config.maximum_forecast_age_seconds:
        reasons.append("STALE_FORECAST_ORIGIN")

    return reasons


def environmental_source_rows(
    report: dict,
) -> list[dict]:
    """Extract and verify environmental source rows."""

    rows = []

    seen_predictions = set()

    seen_sensor_targets = set()

    seen_daily_groups = set()

    source_timezone = ZoneInfo(report["timezone"])

    origin = parse_timestamp(report["forecast_origin"])

    parent_cutoff = parse_timestamp(report["outlook_as_of"])

    for daily_group in report["daily_timeline"]:
        group_key = (
            daily_group["zone_id"],
            daily_group["local_date"],
        )

        if group_key in seen_daily_groups:
            raise ValueError("Duplicate environmental daily group")

        seen_daily_groups.add(group_key)

        points = daily_group["forecast_points"]

        if daily_group["forecast_point_count"] != len(points):
            raise ValueError("Environmental daily forecast count mismatch")

        group_available = 0

        for row in points:
            verify_document(
                row,
                "outlook_row_sha256",
            )

            zone_id, horizon, target = validate_forecast_identity(
                row=row,
                parent=report,
                origin=origin,
            )

            local_date = target.astimezone(source_timezone).date().isoformat()

            if (
                zone_id != daily_group["zone_id"]
                or local_date != daily_group["local_date"]
                or row["local_date"] != local_date
            ):
                raise ValueError("Environmental daily group identity mismatch")

            prediction_id = require_text(
                row["prediction_id"],
                "prediction_id",
            )

            if prediction_id in seen_predictions:
                raise ValueError("Duplicate environmental prediction")

            seen_predictions.add(prediction_id)

            sensor_target = (
                tuple(row[field] for field in IDENTITY_FIELDS),
                horizon,
                target,
            )

            if sensor_target in seen_sensor_targets:
                raise ValueError("Duplicate environmental sensor target")

            seen_sensor_targets.add(sensor_target)

            available = row["descriptive_comparison_available"]

            if type(available) is not bool:
                raise ValueError("Invalid environmental availability indicator")

            expected_status = (
                ENVIRONMENTAL_AVAILABLE_STATUS
                if available
                else "ENVIRONMENTAL_COMPARISON_UNAVAILABLE"
            )

            if row["status"] != expected_status:
                raise ValueError("Environmental availability status mismatch")

            if (
                row.get("landslide_probability") is not None
                or row.get("landslide_risk_level") is not None
            ):
                raise ValueError("Unsupported environmental landslide claim")

            predicted_value = finite_number(
                row["predicted_value"],
                "predicted_value",
            )

            if available:
                if not row["threshold_comparisons"] or row["unavailability_reasons"]:
                    raise ValueError("Inconsistent environmental comparison")

                if target <= parent_cutoff:
                    raise ValueError("Matured environmental forecast marked available")

                lower = finite_number(
                    row["lower_bound"],
                    "lower_bound",
                )

                upper = finite_number(
                    row["upper_bound"],
                    "upper_bound",
                )

                coverage = finite_number(
                    row["nominal_interval_coverage"],
                    "nominal_interval_coverage",
                )

                if not lower <= predicted_value <= upper:
                    raise ValueError("Invalid environmental prediction interval")

                if not 0.0 < coverage < 1.0:
                    raise ValueError("Invalid nominal interval coverage")

                group_available += 1

            rows.append(row)

        if (
            daily_group["comparison_available_count"] != group_available
            or daily_group["comparison_unavailable_count"] != len(points) - group_available
        ):
            raise ValueError("Environmental daily availability count mismatch")

    available_rows = [row for row in rows if row["descriptive_comparison_available"]]

    if report["input_forecast_count"] != len(rows):
        raise ValueError("Environmental forecast count mismatch")

    if report["available_comparison_count"] != len(available_rows) or report[
        "unavailable_comparison_count"
    ] != len(rows) - len(available_rows):
        raise ValueError("Environmental availability count mismatch")

    expected_horizons = sorted({row["horizon_seconds"] for row in available_rows})

    if report["available_horizons_seconds"] != expected_horizons:
        raise ValueError("Environmental horizon summary mismatch")

    return rows


def landslide_source_windows(
    report: dict,
) -> list[dict]:
    """Extract validated landslide event-window forecasts."""

    windows = report["forecast_windows"]

    seen_targets = set()

    seen_forecasts = set()

    origin = parse_timestamp(report["forecast_origin"])

    parent_cutoff = parse_timestamp(report["inference_as_of"])

    available_count = 0

    available_horizons = set()

    for window in windows:
        verify_document(
            window,
            "forecast_window_sha256",
        )

        zone_id, horizon, target = validate_forecast_identity(
            row=window,
            parent=report,
            origin=origin,
        )

        identity = (
            zone_id,
            horizon,
        )

        if identity in seen_targets:
            raise ValueError("Duplicate landslide zone horizon")

        seen_targets.add(identity)

        forecast_id = window["forecast_window_sha256"]

        if forecast_id in seen_forecasts:
            raise ValueError("Duplicate landslide forecast identity")

        seen_forecasts.add(forecast_id)

        if window["snapshot_sha256"] != report["snapshot_sha256"]:
            raise ValueError("Landslide snapshot mismatch")

        if window["parent_evaluation_report_sha256"] != report["parent_evaluation_report_sha256"]:
            raise ValueError("Landslide evaluation parent mismatch")

        if window["target_semantics"] != LANDSLIDE_TARGET_SEMANTICS:
            raise ValueError("Unsupported landslide target semantics")

        if (
            window["window_start_inclusive"] is not True
            or window["window_end_inclusive"] is not False
        ):
            raise ValueError("Invalid landslide event-window boundary")

        if (
            window.get("field_probability_verified") is not False
            or window.get("automatic_warning_authorized") is not False
        ):
            raise ValueError("Unsupported landslide authorization")

        available = window["status"] == LANDSLIDE_AVAILABLE_STATUS

        if available:
            if target <= parent_cutoff:
                raise ValueError("Expired landslide window marked available")

            if window["reasons"]:
                raise ValueError("Available landslide window has blockers")

            validate_score(
                window["raw_development_score"],
                "raw_development_score",
            )

            validate_score(
                window["calibrated_development_score"],
                "calibrated_development_score",
            )

            for field in (
                "group_id",
                "model",
                "artifact_sha256",
                "manifest_sha256",
                "calibration_sha256",
                "group_evaluation_sha256",
            ):
                require_text(
                    window[field],
                    field,
                )

            available_count += 1

            available_horizons.add(horizon)

        elif (
            window["raw_development_score"] is not None
            or window["calibrated_development_score"] is not None
        ):
            raise ValueError("Unavailable landslide window contains scores")

    if report["forecast_window_count"] != len(windows):
        raise ValueError("Landslide forecast count mismatch")

    if (
        report["available_forecast_count"] != available_count
        or report["unavailable_forecast_count"] != len(windows) - available_count
    ):
        raise ValueError("Landslide availability count mismatch")

    if report["available_horizons_seconds"] != sorted(available_horizons):
        raise ValueError("Landslide horizon summary mismatch")

    return windows


def build_environmental_entry(
    *,
    row: dict,
    origin: datetime,
    as_of: datetime,
    config: UnifiedForecastTimelineConfig,
) -> dict:
    """Build an environmental timeline entry with safe display values."""

    target = parse_timestamp(row["target_at"])

    reasons = list(row["unavailability_reasons"])

    reasons.extend(
        availability_reasons(
            origin=origin,
            target=target,
            as_of=as_of,
            config=config,
        )
    )

    parent_available = row["descriptive_comparison_available"]

    if not parent_available and not reasons:
        reasons.append("PARENT_COMPARISON_UNAVAILABLE")

    available = parent_available and not reasons

    return {
        "prediction_id": row["prediction_id"],
        "sensor_instance_id": row["sensor_instance_id"],
        "family": row["family"],
        "canonical_unit": row["canonical_unit"],
        "model_id": row["model_id"],
        "parent_status": row["status"],
        "display_available": available,
        "display_predicted_value": (row["predicted_value"] if available else None),
        "display_lower_bound": (row["lower_bound"] if available else None),
        "display_upper_bound": (row["upper_bound"] if available else None),
        "nominal_interval_coverage": (row["nominal_interval_coverage"] if available else None),
        "threshold_comparisons": (deepcopy(row["threshold_comparisons"]) if available else []),
        "unavailability_reasons": sorted(set(reasons)),
        "source_row_sha256": row["outlook_row_sha256"],
        "source_row": deepcopy(row),
        "production_approval": False,
    }


def build_landslide_entry(
    *,
    window: dict,
    origin: datetime,
    as_of: datetime,
    config: UnifiedForecastTimelineConfig,
) -> dict:
    """Build a future event-window entry without claiming field probability."""

    target = parse_timestamp(window["target_at"])

    reasons = list(window["reasons"])

    reasons.extend(
        availability_reasons(
            origin=origin,
            target=target,
            as_of=as_of,
            config=config,
        )
    )

    parent_available = window["status"] == LANDSLIDE_AVAILABLE_STATUS

    if not parent_available and not reasons:
        reasons.append("PARENT_LANDSLIDE_SCORE_UNAVAILABLE")

    available = parent_available and not reasons

    return {
        "forecast_window_sha256": window["forecast_window_sha256"],
        "model": window["model"],
        "group_id": window["group_id"],
        "parent_status": window["status"],
        "display_available": available,
        "display_raw_development_score": (window["raw_development_score"] if available else None),
        "display_calibrated_development_score": (
            window["calibrated_development_score"] if available else None
        ),
        "window_start": origin.isoformat(),
        "window_end": target.isoformat(),
        "window_start_inclusive": True,
        "window_end_inclusive": False,
        "target_semantics": LANDSLIDE_TARGET_SEMANTICS,
        "unavailability_reasons": sorted(set(reasons)),
        "source_window": deepcopy(window),
        "landslide_probability": None,
        "landslide_risk_level": None,
        "field_probability_verified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def build_unified_forecast_timeline(
    *,
    environmental_report: dict,
    landslide_report: dict,
    as_of: datetime,
    config: UnifiedForecastTimelineConfig | None = None,
) -> dict:
    """Combine exact environmental and landslide forecast targets."""

    if config is None:
        config = load_unified_timeline_config()

    as_of = utc_datetime(as_of)

    origin = verify_parent_reports(
        environmental_report=environmental_report,
        landslide_report=landslide_report,
        as_of=as_of,
    )

    timezone = ZoneInfo(config.timezone)

    environmental_rows = environmental_source_rows(environmental_report)

    landslide_windows = landslide_source_windows(landslide_report)

    environmental_index = defaultdict(list)

    landslide_index = {}

    zone_ids = set()

    for row in environmental_rows:
        target = parse_timestamp(row["target_at"])

        key = (
            row["zone_id"],
            target,
        )

        environmental_index[key].append(row)

        zone_ids.add(row["zone_id"])

    for window in landslide_windows:
        target = parse_timestamp(window["target_at"])

        key = (
            window["zone_id"],
            target,
        )

        landslide_index[key] = window

        zone_ids.add(window["zone_id"])

    # Preserve landslide zones even when their current
    # forecast window list is empty.

    for zone in landslide_report.get("zones", []):
        zone_ids.add(
            require_text(
                zone["zone_id"],
                "zone_id",
            )
        )

    timeline_keys = sorted(set(environmental_index) | set(landslide_index))

    daily_index = defaultdict(list)

    environmental_available_count = 0

    landslide_available_count = 0

    environmental_horizons = set()

    landslide_horizons = set()

    for zone_id, target in timeline_keys:
        key = (
            zone_id,
            target,
        )

        horizon = int((target - origin).total_seconds())

        environmental_entries = [
            build_environmental_entry(
                row=row,
                origin=origin,
                as_of=as_of,
                config=config,
            )
            for row in sorted(
                environmental_index.get(key, []),
                key=lambda item: (
                    item["sensor_instance_id"],
                    item["prediction_id"],
                ),
            )
        ]

        window = landslide_index.get(key)

        landslide_entry = (
            build_landslide_entry(
                window=window,
                origin=origin,
                as_of=as_of,
                config=config,
            )
            if window is not None
            else None
        )

        environmental_count = sum(entry["display_available"] for entry in environmental_entries)

        landslide_available = landslide_entry is not None and landslide_entry["display_available"]

        environmental_available_count += environmental_count

        landslide_available_count += int(landslide_available)

        if environmental_count:
            environmental_horizons.add(horizon)

        if landslide_available:
            landslide_horizons.add(horizon)

        if environmental_count and landslide_available:
            status = "BOTH_AVAILABLE"

        elif environmental_count:
            status = "ENVIRONMENTAL_ONLY_AVAILABLE"

        elif landslide_available:
            status = "LANDSLIDE_ONLY_AVAILABLE"

        else:
            status = "NO_CURRENT_FORECAST_AVAILABLE"

        local_target = target.astimezone(timezone)

        local_date = local_target.date().isoformat()

        point = {
            "zone_id": zone_id,
            "source_origin": environmental_report["source_origin"],
            "snapshot_sha256": environmental_report["snapshot_sha256"],
            "forecast_origin": origin.isoformat(),
            "target_at": target.isoformat(),
            "local_target_at": local_target.isoformat(),
            "local_date": local_date,
            "horizon_seconds": horizon,
            "status": status,
            "environmental_forecast_count": len(environmental_entries),
            "environmental_available_count": (environmental_count),
            "environmental_unavailable_count": (len(environmental_entries) - environmental_count),
            "environmental_forecasts": (environmental_entries),
            "landslide_forecast_present": (landslide_entry is not None),
            "landslide_forecast_available": (landslide_available),
            "landslide_forecast": landslide_entry,
            "combined_risk_level": None,
            "landslide_probability": None,
            "automatic_warning_authorized": False,
            "production_approval": False,
        }

        point["timeline_point_sha256"] = canonical_sha256(point)

        daily_index[
            (
                zone_id,
                local_date,
            )
        ].append(point)

    daily_timeline = []

    for (zone_id, local_date), points in sorted(daily_index.items()):
        day_environmental_horizons = sorted(
            {
                point["horizon_seconds"]
                for point in points
                if point["environmental_available_count"] > 0
            }
        )

        day_landslide_horizons = sorted(
            {point["horizon_seconds"] for point in points if point["landslide_forecast_available"]}
        )

        daily_group = {
            "zone_id": zone_id,
            "local_date": local_date,
            "forecast_point_count": len(points),
            "environmental_available_count": sum(
                point["environmental_available_count"] for point in points
            ),
            "landslide_available_count": sum(
                point["landslide_forecast_available"] for point in points
            ),
            "environmental_available_horizons_seconds": (day_environmental_horizons),
            "landslide_available_horizons_seconds": (day_landslide_horizons),
            "forecast_points": points,
            "landslide_scores_grouped_by": ("WINDOW_END_LOCAL_DATE"),
            "daily_landslide_probability": None,
            "daily_landslide_risk_level": None,
            "continuous_daily_coverage_verified": False,
            "production_approval": False,
        }

        daily_group["daily_group_sha256"] = canonical_sha256(daily_group)

        daily_timeline.append(daily_group)

    zone_summaries = []

    for zone_id in sorted(zone_ids):
        days = [day for day in daily_timeline if day["zone_id"] == zone_id]

        zone_environmental_horizons = sorted(
            {horizon for day in days for horizon in day["environmental_available_horizons_seconds"]}
        )

        zone_landslide_horizons = sorted(
            {horizon for day in days for horizon in day["landslide_available_horizons_seconds"]}
        )

        zone_summaries.append(
            {
                "zone_id": zone_id,
                "daily_group_count": len(days),
                "environmental_available_horizons_seconds": (zone_environmental_horizons),
                "landslide_available_horizons_seconds": (zone_landslide_horizons),
                "maximum_environmental_horizon_seconds": max(
                    zone_environmental_horizons,
                    default=None,
                ),
                "maximum_landslide_horizon_seconds": max(
                    zone_landslide_horizons,
                    default=None,
                ),
                "continuous_coverage_verified": False,
            }
        )

    environmental_available = environmental_available_count > 0

    landslide_available = landslide_available_count > 0

    if not timeline_keys:
        status = "NO_FORECAST_POINTS"

    elif environmental_available and landslide_available:
        status = "BOTH_FORECAST_STREAMS_AVAILABLE"

    elif environmental_available:
        status = "ENVIRONMENTAL_ONLY_AVAILABLE"

    elif landslide_available:
        status = "LANDSLIDE_ONLY_AVAILABLE"

    else:
        status = "NO_CURRENT_FORECASTS_AVAILABLE"

    available_horizons = sorted(environmental_horizons | landslide_horizons)

    shared_horizons = sorted(
        {
            point["horizon_seconds"]
            for day in daily_timeline
            for point in day["forecast_points"]
            if point["status"] == "BOTH_AVAILABLE"
        }
    )

    report = {
        "timeline_version": TIMELINE_VERSION,
        "status": status,
        "source_origin": environmental_report["source_origin"],
        "snapshot_sha256": environmental_report["snapshot_sha256"],
        "forecast_origin": origin.isoformat(),
        "timeline_as_of": as_of.isoformat(),
        "timezone": config.timezone,
        "configuration": config.model_dump(mode="json"),
        "configuration_sha256": canonical_sha256(config.model_dump(mode="json")),
        "parent_environmental_outlook_sha256": (environmental_report["outlook_report_sha256"]),
        "parent_landslide_inference_sha256": (landslide_report["inference_report_sha256"]),
        "parent_environmental_status": (environmental_report["status"]),
        "parent_landslide_status": (landslide_report["status"]),
        "environmental_outlook_as_of": (environmental_report["outlook_as_of"]),
        "landslide_inference_as_of": (landslide_report["inference_as_of"]),
        "zone_count": len(zone_summaries),
        "daily_group_count": len(daily_timeline),
        "forecast_point_count": len(timeline_keys),
        "environmental_input_count": len(environmental_rows),
        "environmental_available_count": (environmental_available_count),
        "environmental_unavailable_count": (
            len(environmental_rows) - environmental_available_count
        ),
        "landslide_input_count": len(landslide_windows),
        "landslide_available_count": (landslide_available_count),
        "landslide_unavailable_count": (len(landslide_windows) - landslide_available_count),
        "environmental_available_horizons_seconds": sorted(environmental_horizons),
        "landslide_available_horizons_seconds": sorted(landslide_horizons),
        "shared_available_horizons_seconds": (shared_horizons),
        "available_horizons_seconds": (available_horizons),
        "maximum_environmental_horizon_seconds": max(
            environmental_horizons,
            default=None,
        ),
        "maximum_landslide_horizon_seconds": max(
            landslide_horizons,
            default=None,
        ),
        "maximum_available_horizon_seconds": max(
            available_horizons,
            default=None,
        ),
        "zones": zone_summaries,
        "daily_timeline": daily_timeline,
        "dynamic_horizon_enabled": True,
        "environmental_forecasts_available": (environmental_available),
        "landslide_development_scores_available": (landslide_available),
        "parent_report_integrity_verified": True,
        "parent_pipeline_reexecuted": False,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "continuous_coverage_verified": False,
        "cross_horizon_coherence_verified": False,
        "daily_landslide_probability_generated": False,
        "field_probability_verified": False,
        "risk_classification_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["timeline_report_sha256"] = canonical_sha256(report)

    return report


def read_json(
    path: str | Path,
) -> dict:
    """Load a generated JSON report."""

    document = json.loads(Path(path).read_text(encoding="utf-8-sig"))

    if not isinstance(document, dict):
        raise ValueError("Input report must be a JSON object")

    return document


def write_timeline_report(
    *,
    report: dict,
    path: str | Path,
) -> Path:
    """Store a timeline without overwriting existing evidence."""

    output = Path(path)

    output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with output.open(
        "x",
        encoding="utf-8",
    ) as handle:
        json.dump(
            report,
            handle,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )

        handle.write("\n")

    return output


def main() -> None:
    """Command-line entry point for unified timeline generation."""

    parser = argparse.ArgumentParser(
        description=("Build the unified GeoNex C3 forecasting timeline.")
    )

    parser.add_argument(
        "--environmental-report",
        required=True,
    )

    parser.add_argument(
        "--landslide-report",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=None,
    )

    parser.add_argument(
        "--as-of",
        default=None,
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    arguments = parser.parse_args()

    config = load_unified_timeline_config(arguments.config)

    environmental_report = read_json(arguments.environmental_report)

    landslide_report = read_json(arguments.landslide_report)

    as_of = parse_timestamp(arguments.as_of) if arguments.as_of is not None else datetime.now(UTC)

    report = build_unified_forecast_timeline(
        environmental_report=environmental_report,
        landslide_report=landslide_report,
        as_of=as_of,
        config=config,
    )

    output = write_timeline_report(
        report=report,
        path=arguments.output,
    )

    summary = {
        field: value
        for field, value in report.items()
        if field
        not in (
            "zones",
            "daily_timeline",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(f"Unified forecast timeline: {output}")


if __name__ == "__main__":
    main()
