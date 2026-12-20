"""Build dynamic development forecast timelines for GeoNex C3."""

import argparse
import json
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

TIMELINE_VERSION = "operational-forecast-timeline-1.0.0"

INFERENCE_VERSION = "operational-ml-inference-1.0.0"

AVAILABLE = "FORECAST_AVAILABLE"

COMPETING = "MULTIPLE_MODEL_CANDIDATES"


def parse_timestamp(value: str) -> datetime:
    """Parse a timezone-aware timestamp."""

    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string")

    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp: {value}") from exc

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")

    return timestamp.astimezone(UTC)


def require_text(
    document: dict,
    field: str,
) -> str:
    """Read a required non-empty string."""

    value = document.get(field)

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid required field: {field}")

    return value


def require_positive_integer(
    value: object,
    name: str,
) -> int:
    """Validate an integer greater than zero."""

    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")

    return value


def require_finite_number(
    value: object,
    name: str,
) -> float:
    """Validate a finite numerical forecast."""

    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError(f"{name} must be numeric")

    result = float(value)

    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")

    return result


def verify_inference_report(
    report: dict,
) -> None:
    """Verify the original inference report."""

    if not isinstance(report, dict):
        raise ValueError("Inference report must be an object")

    if report.get("inference_version") != INFERENCE_VERSION:
        raise ValueError("Unsupported inference version")

    recorded_checksum = require_text(
        report,
        "inference_report_sha256",
    )

    payload = {key: value for key, value in report.items() if key != "inference_report_sha256"}

    calculated_checksum = canonical_sha256(payload)

    if recorded_checksum != calculated_checksum:
        raise ValueError("Inference report checksum mismatch")

    if report.get("development_forecasts_only") is not True:
        raise ValueError("Only development forecasts are supported")

    for field in (
        "production_approval",
        "automatic_warning_authorized",
        "landslide_predictions_generated",
    ):
        if report.get(field) is not False:
            raise ValueError(f"Unsupported inference authorization: {field}")

    require_text(
        report,
        "source_origin",
    )

    require_text(
        report,
        "snapshot_sha256",
    )

    parse_timestamp(report["forecast_origin"])

    predictions = report.get("predictions")

    if not isinstance(predictions, list):
        raise ValueError("Predictions must be a list")

    count = report.get("prediction_count")

    if isinstance(count, bool) or not isinstance(count, int) or count != len(predictions):
        raise ValueError("Prediction count mismatch")

    if report.get("predictions_generated") is not bool(predictions):
        raise ValueError("Prediction status mismatch")

    requested_horizon = report.get("requested_horizon_seconds")

    if requested_horizon is not None:
        require_positive_integer(
            requested_horizon,
            "Requested horizon",
        )


def validate_prediction(
    prediction: dict,
    report: dict,
) -> None:
    """Validate a prediction against its parent report."""

    if not isinstance(prediction, dict):
        raise ValueError("Prediction must be an object")

    for field in (
        "prediction_id",
        "model_id",
        "model_name",
        "model_artifact_sha256",
        "source_origin",
        "zone_id",
        "sensor_instance_id",
        "family",
        "canonical_unit",
        "calibration_version",
        "snapshot_sha256",
    ):
        require_text(
            prediction,
            field,
        )

    if prediction["source_origin"] != report["source_origin"]:
        raise ValueError("Prediction source origin mismatch")

    if prediction["snapshot_sha256"] != report["snapshot_sha256"]:
        raise ValueError("Prediction snapshot mismatch")

    prediction_origin = parse_timestamp(prediction["forecast_origin"])

    report_origin = parse_timestamp(report["forecast_origin"])

    if prediction_origin != report_origin:
        raise ValueError("Prediction forecast origin mismatch")

    horizon = require_positive_integer(
        prediction.get("horizon_seconds"),
        "Prediction horizon",
    )

    requested_horizon = report.get("requested_horizon_seconds")

    if requested_horizon is not None and requested_horizon != horizon:
        raise ValueError("Prediction requested horizon mismatch")

    target = parse_timestamp(prediction["target_at"])

    expected_target = prediction_origin + timedelta(seconds=horizon)

    if target != expected_target:
        raise ValueError("Prediction target timestamp mismatch")

    require_finite_number(
        prediction.get("predicted_value"),
        "Predicted value",
    )

    if prediction.get("prediction_status") != "DEVELOPMENT_SENSOR_FORECAST":
        raise ValueError("Unsupported prediction status")

    if prediction.get("production_approval") is not False:
        raise ValueError("Production forecasts are unsupported")

    if (
        prediction.get("actual_reconciled") is not False
        or prediction.get("actual_value") is not None
    ):
        raise ValueError("Expected an unreconciled forecast")


def describe_horizon(
    seconds: int,
) -> str:
    """Create a readable horizon label."""

    require_positive_integer(
        seconds,
        "Horizon",
    )

    remaining = seconds

    units = (
        ("d", 86400),
        ("h", 3600),
        ("m", 60),
        ("s", 1),
    )

    parts = []

    for label, divisor in units:
        quantity, remaining = divmod(
            remaining,
            divisor,
        )

        if quantity:
            parts.append(f"{quantity}{label}")

    return " ".join(parts)


def group_predictions(
    predictions: list[dict],
) -> dict:
    """Group by independent sensor identity."""

    groups = defaultdict(list)

    seen_prediction_ids = set()

    sensor_contracts = {}

    seen_model_targets = set()

    for prediction in predictions:
        prediction_id = prediction["prediction_id"]

        if prediction_id in seen_prediction_ids:
            raise ValueError("Duplicate prediction identity")

        seen_prediction_ids.add(prediction_id)

        key = (
            prediction["source_origin"],
            prediction["zone_id"],
            prediction["sensor_instance_id"],
        )

        sensor_contract = (
            prediction["family"],
            prediction["canonical_unit"],
            prediction["calibration_version"],
        )

        if key in sensor_contracts and sensor_contracts[key] != sensor_contract:
            raise ValueError("Conflicting sensor forecast contracts")

        sensor_contracts[key] = sensor_contract

        model_target = (
            *key,
            prediction["model_id"],
            prediction["horizon_seconds"],
        )

        if model_target in seen_model_targets:
            raise ValueError("Duplicate model target forecast")

        seen_model_targets.add(model_target)

        groups[key].append(prediction)

    return dict(groups)


def build_timeline_point(
    candidates: list[dict],
    timezone: ZoneInfo,
) -> dict:
    """Construct a single exact future timeline point."""

    ordered = sorted(
        candidates,
        key=lambda item: (
            item["model_id"],
            item["prediction_id"],
        ),
    )

    first = ordered[0]

    horizon = first["horizon_seconds"]

    target_at = parse_timestamp(first["target_at"])

    local_target = target_at.astimezone(timezone)

    selected = first if len(ordered) == 1 else None

    status = AVAILABLE if selected is not None else COMPETING

    return {
        "horizon_seconds": horizon,
        "horizon_label": describe_horizon(horizon),
        "target_at": target_at.isoformat(),
        "local_target_at": (local_target.isoformat()),
        "local_date": (local_target.date().isoformat()),
        "status": status,
        "candidate_count": len(ordered),
        "selected_prediction_id": (selected["prediction_id"] if selected is not None else None),
        "selected_model_id": (selected["model_id"] if selected is not None else None),
        "predicted_value": (selected["predicted_value"] if selected is not None else None),
        "canonical_unit": first["canonical_unit"],
        "uncertainty_status": (
            selected.get(
                "uncertainty_status",
                "NOT_CALIBRATED",
            )
            if selected is not None
            else "MODEL_SELECTION_REQUIRED"
        ),
        "candidates": ordered,
        "actual_value": None,
        "reconciliation_status": (
            "AWAITING_ACTUAL" if selected is not None else "AWAITING_MODEL_SELECTION"
        ),
        "production_approval": False,
    }


def build_date_groups(
    points: list[dict],
) -> list[dict]:
    """Group timeline points by local calendar date."""

    by_date = defaultdict(list)

    for point in points:
        by_date[point["local_date"]].append(point)

    return [
        {
            "local_date": date,
            "point_count": len(by_date[date]),
            "available_point_count": sum(point["status"] == AVAILABLE for point in by_date[date]),
            "target_times": [point["local_target_at"] for point in by_date[date]],
        }
        for date in sorted(by_date)
    ]


def build_sensor_timeline(
    predictions: list[dict],
    timezone: ZoneInfo,
) -> dict:
    """Build a dynamically sized sensor timeline."""

    if not predictions:
        raise ValueError("Cannot build an empty sensor timeline")

    first = predictions[0]

    by_horizon = defaultdict(list)

    for prediction in predictions:
        by_horizon[prediction["horizon_seconds"]].append(prediction)

    points = [
        build_timeline_point(
            by_horizon[horizon],
            timezone,
        )
        for horizon in sorted(by_horizon)
    ]

    candidate_horizons = [point["horizon_seconds"] for point in points]

    available_horizons = [
        point["horizon_seconds"] for point in points if point["status"] == AVAILABLE
    ]

    competing_horizons = [
        point["horizon_seconds"] for point in points if point["status"] == COMPETING
    ]

    maximum_available = max(available_horizons) if available_horizons else None

    origin = parse_timestamp(first["forecast_origin"])

    maximum_target = (
        origin + timedelta(seconds=maximum_available) if maximum_available is not None else None
    )

    return {
        "source_origin": first["source_origin"],
        "zone_id": first["zone_id"],
        "sensor_instance_id": first["sensor_instance_id"],
        "family": first["family"],
        "canonical_unit": first["canonical_unit"],
        "calibration_version": first["calibration_version"],
        "forecast_origin": origin.isoformat(),
        "candidate_horizons_seconds": (candidate_horizons),
        "available_horizons_seconds": (available_horizons),
        "competing_horizons_seconds": (competing_horizons),
        "maximum_candidate_horizon_seconds": (max(candidate_horizons)),
        "maximum_available_horizon_seconds": (maximum_available),
        "maximum_available_horizon_label": (
            describe_horizon(maximum_available) if maximum_available is not None else None
        ),
        "maximum_available_target_at": (
            maximum_target.isoformat() if maximum_target is not None else None
        ),
        "maximum_available_local_target_at": (
            maximum_target.astimezone(timezone).isoformat() if maximum_target is not None else None
        ),
        "timeline_point_count": len(points),
        "available_point_count": len(available_horizons),
        "competing_point_count": len(competing_horizons),
        "date_groups": build_date_groups(points),
        "timeline_points": points,
        "continuous_coverage_verified": False,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "production_approval": False,
    }


def build_zone_summaries(
    sensors: list[dict],
) -> list[dict]:
    """Summarize sensor forecast availability by zone."""

    by_zone = defaultdict(list)

    for sensor in sensors:
        by_zone[sensor["zone_id"]].append(sensor)

    summaries = []

    for zone_id in sorted(by_zone):
        zone_sensors = by_zone[zone_id]

        available_sets = [set(sensor["available_horizons_seconds"]) for sensor in zone_sensors]

        shared_horizons = sorted(set.intersection(*available_sets))

        any_horizons = sorted(set.union(*available_sets))

        summaries.append(
            {
                "zone_id": zone_id,
                "sensor_timeline_count": len(zone_sensors),
                "sensor_instance_ids": [sensor["sensor_instance_id"] for sensor in zone_sensors],
                "available_horizons_seconds": (any_horizons),
                "shared_horizons_seconds": (shared_horizons),
                "maximum_any_sensor_horizon_seconds": (max(any_horizons) if any_horizons else None),
                "maximum_shared_horizon_seconds": (
                    max(shared_horizons) if shared_horizons else None
                ),
                "complete_zone_sensor_coverage_verified": (False),
                "landslide_risk_calculated": False,
                "production_approval": False,
            }
        )

    return summaries


def build_operational_forecast_timeline(
    inference_report: dict,
    *,
    timezone_name: str = "Asia/Colombo",
) -> dict:
    """Build the date-wise C3 development forecast timeline."""

    verify_inference_report(inference_report)

    timezone = ZoneInfo(timezone_name)

    predictions = inference_report["predictions"]

    for prediction in predictions:
        validate_prediction(
            prediction,
            inference_report,
        )

    generated_horizons = sorted({prediction["horizon_seconds"] for prediction in predictions})

    if inference_report.get("generated_horizons_seconds") != generated_horizons:
        raise ValueError("Generated inference horizons mismatch")

    groups = group_predictions(predictions)

    sensors = [
        build_sensor_timeline(
            groups[key],
            timezone,
        )
        for key in sorted(groups)
    ]

    available_horizons = sorted(
        {horizon for sensor in sensors for horizon in sensor["available_horizons_seconds"]}
    )

    total_available = sum(sensor["available_point_count"] for sensor in sensors)

    total_competing = sum(sensor["competing_point_count"] for sensor in sensors)

    if not predictions:
        status = "NO_SENSOR_FORECASTS"

    elif total_available == 0:
        status = "MODEL_SELECTION_REQUIRED"

    elif total_competing:
        status = "PARTIAL_TIMELINE"

    else:
        status = "DEVELOPMENT_TIMELINE_AVAILABLE"

    forecast_origin = parse_timestamp(inference_report["forecast_origin"])

    maximum_horizon = max(available_horizons) if available_horizons else None

    report = {
        "timeline_version": TIMELINE_VERSION,
        "status": status,
        "source_origin": inference_report["source_origin"],
        "timezone": timezone_name,
        "forecast_origin": (forecast_origin.isoformat()),
        "local_forecast_origin": (forecast_origin.astimezone(timezone).isoformat()),
        "snapshot_sha256": inference_report["snapshot_sha256"],
        "parent_inference_report_sha256": (inference_report["inference_report_sha256"]),
        "requested_horizon_seconds": (inference_report.get("requested_horizon_seconds")),
        "parent_inference_status": (inference_report.get("status")),
        "input_prediction_count": len(predictions),
        "sensor_timeline_count": len(sensors),
        "zone_count": len({sensor["zone_id"] for sensor in sensors}),
        "timeline_point_count": (total_available + total_competing),
        "available_timeline_point_count": (total_available),
        "competing_timeline_point_count": (total_competing),
        "candidate_horizons_seconds": (generated_horizons),
        "available_horizons_seconds": (available_horizons),
        "maximum_available_horizon_seconds": (maximum_horizon),
        "maximum_available_horizon_label": (
            describe_horizon(maximum_horizon) if maximum_horizon is not None else None
        ),
        "zones": build_zone_summaries(sensors),
        "sensors": sensors,
        "timeline_generated": (total_available > 0),
        "dynamic_horizon_enabled": True,
        "development_forecasts_only": True,
        "champion_selection_completed": False,
        "continuous_coverage_verified": False,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "risk_thresholds_adapted": False,
        "landslide_predictions_generated": False,
        "automatic_learning_performed": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["timeline_sha256"] = canonical_sha256(report)

    return report


def load_inference_report(
    path: str | Path,
) -> dict:
    """Load a previously generated inference report."""

    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main() -> None:
    """Run the operational timeline CLI."""

    parser = argparse.ArgumentParser(description=("Build GeoNex C3 dynamic forecast timelines"))

    parser.add_argument(
        "--inference-report",
        required=True,
    )

    parser.add_argument(
        "--timezone",
        default="Asia/Colombo",
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    args = parser.parse_args()

    inference_report = load_inference_report(args.inference_report)

    report = build_operational_forecast_timeline(
        inference_report,
        timezone_name=args.timezone,
    )

    output = Path(args.output)

    output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with output.open(
        "x",
        encoding="utf-8",
    ) as file:
        json.dump(
            report,
            file,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )

        file.write("\n")

    summary = {
        key: value
        for key, value in report.items()
        if key
        not in (
            "sensors",
            "zones",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Operational forecast timeline: {output}")


if __name__ == "__main__":
    main()
