"""Date-wise research environmental forecast timelines for GeoNex C3."""

import argparse
import json
from collections import Counter
from datetime import timedelta
from pathlib import Path
from typing import Any

from components.c3_forecasting.adaptive_environmental_thresholds import (
    classify_reference_value,
    finite_number,
    parse_timestamp,
    required_text,
    validate_physical_value,
)
from components.c3_forecasting.environmental_horizon_capability import (
    PASSED,
    file_sha256,
    load_verified_test_report,
    normalize_horizons,
)
from components.c3_forecasting.environmental_uncertainty_calibration import (
    build_prediction_interval,
    read_jsonl,
)

TIMELINE_VERSION = "environmental-forecast-timeline-1.0.0"


def read_report(
    path: str | Path,
) -> dict[str, Any]:
    """Load a JSON research artifact."""

    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sensor_key(
    record: dict[str, Any],
) -> tuple[str, str]:
    """Identify a sensor within its research zone."""

    return (
        required_text(
            record["zone_id"],
            "Zone ID",
        ),
        required_text(
            record["sensor_instance_id"],
            "Sensor ID",
        ),
    )


def forecast_key(
    record: dict[str, Any],
) -> tuple[str, str, int]:
    """Identify an exact sensor and forecasting horizon."""

    horizon = record["horizon_seconds"]

    if type(horizon) is not int or horizon <= 0:
        raise ValueError("Invalid forecast horizon")

    return (
        *sensor_key(record),
        horizon,
    )


def index_capability(
    capability: dict[str, Any],
) -> dict:
    """Index all known sensor capability groups."""

    index = {}

    for sensor in capability["sensors"]:
        for horizon in sensor["horizons"]:
            group = {
                "zone_id": sensor["zone_id"],
                "sensor_instance_id": sensor["sensor_instance_id"],
                "family": sensor["family"],
                "canonical_unit": sensor["canonical_unit"],
                **horizon,
            }

            key = forecast_key(group)

            if key in index:
                raise ValueError("Duplicate capability group")

            index[key] = group

    return index


def index_reference_profiles(
    threshold_report: dict[str, Any],
) -> dict:
    """Index threshold profiles without combining different sources."""

    index = {}

    source_id = threshold_report["source_id"]

    for profile in threshold_report["sensors"]:
        if profile["source_id"] != source_id:
            raise ValueError("Threshold research source mismatch")

        key = sensor_key(profile)

        if key in index:
            raise ValueError("Duplicate reference profile")

        index[key] = profile

    return index


def index_uncertainty(
    uncertainty_report: dict[str, Any],
) -> dict:
    """Index uncertainty information by sensor and horizon."""

    index = {}

    for group in uncertainty_report["groups"]:
        key = forecast_key(group)

        if key in index:
            raise ValueError("Duplicate uncertainty group")

        index[key] = group

    return index


def validate_research_context(
    capability: dict[str, Any],
    threshold_report: dict[str, Any],
    uncertainty_report: dict[str, Any],
) -> None:
    """Reject incompatible or operationally marked research artifacts."""

    reports = (
        capability,
        threshold_report,
        uncertainty_report,
    )

    for report in reports:
        if report.get("data_purpose") != "RESEARCH":
            raise ValueError("Only research artifacts are supported")

        if report.get("production_approval") is not False:
            raise ValueError("Unexpected production approval")

    if capability.get("capability_version") != ("environmental-horizon-capability-1.0.0"):
        raise ValueError("Unsupported capability report version")

    if threshold_report.get("threshold_version") != ("adaptive-environmental-thresholds-1.0.0"):
        raise ValueError("Unsupported threshold report version")

    if uncertainty_report.get("calibration_version") != ("environmental-uncertainty-1.0.0"):
        raise ValueError("Unsupported uncertainty report version")

    if capability["parent_dataset_sha256"] != (threshold_report["parent_dataset_sha256"]):
        raise ValueError("Threshold dataset identity mismatch")

    if capability["selection_report_sha256"] != (uncertainty_report["selection_report_sha256"]):
        raise ValueError("Uncertainty model selection identity mismatch")

    if capability["source_test_report_sha256"] != (uncertainty_report["source_test_report_sha256"]):
        raise ValueError("Uncertainty test report identity mismatch")


def load_predictions_at_origin(
    records,
    *,
    forecast_origin,
    capability_index: dict,
) -> dict:
    """Load archived predictions from exactly one research origin.

    Actual measurement values and prediction errors are not used.
    """

    origin = parse_timestamp(forecast_origin)

    predictions = {}

    for record in records:
        record_origin = parse_timestamp(record["forecast_origin"])

        if record_origin != origin:
            continue

        if record.get("partition") != "TEST":
            raise ValueError("Expected archived TEST prediction records")

        key = forecast_key(record)

        if key not in capability_index:
            raise ValueError("Unknown archived prediction group")

        if key in predictions:
            raise ValueError("Duplicate prediction at forecast origin")

        group = capability_index[key]

        for field in (
            "family",
            "canonical_unit",
            "selected_strategy",
            "selected_model",
        ):
            if record.get(field) != group.get(field):
                raise ValueError(f"Archived prediction identity mismatch: {field}")

        target = parse_timestamp(record["target_at"])

        expected_target = origin + timedelta(seconds=group["horizon_seconds"])

        if target != expected_target:
            raise ValueError("Archived prediction target mismatch")

        value = record.get("predicted_value")

        if value is not None:
            value = finite_number(
                value,
                "Archived predicted value",
            )

        predictions[key] = value

    if not predictions:
        raise ValueError("No archived predictions at requested forecast origin")

    return predictions


def assess_reference(
    *,
    predicted_value: float,
    group: dict[str, Any],
    profile: dict[str, Any] | None,
    forecast_origin,
    maximum_reference_age_days: int,
) -> dict[str, Any]:
    """Use only a suitable environmental reference snapshot."""

    result = {
        "reference_status": "REFERENCE_UNAVAILABLE",
        "reference_as_of": None,
        "reference_age_seconds": None,
        "reference_thresholds": None,
        "reference_classification": None,
        "reference_tied_thresholds": False,
        "hazard_threshold_validated": False,
    }

    if profile is None:
        return result

    origin = parse_timestamp(forecast_origin)

    reference_as_of = parse_timestamp(profile["as_of"])

    if profile["family"] != group["family"] or profile["canonical_unit"] != group["canonical_unit"]:
        raise ValueError("Reference sensor metadata mismatch")

    result["reference_as_of"] = reference_as_of.isoformat()

    age = (origin - reference_as_of).total_seconds()

    result["reference_age_seconds"] = age

    if age < 0:
        result["reference_status"] = "REFERENCE_NOT_AVAILABLE_AT_ORIGIN"

        return result

    result["reference_thresholds"] = profile.get("thresholds")

    result["reference_tied_thresholds"] = profile.get("tied_thresholds") is True

    if profile.get("thresholds") is None:
        result["reference_status"] = profile.get(
            "threshold_status",
            "REFERENCE_UNAVAILABLE",
        )

        return result

    if age > maximum_reference_age_days * 86400:
        result["reference_status"] = "STALE_REFERENCE_SNAPSHOT"

        return result

    if result["reference_tied_thresholds"]:
        result["reference_status"] = "TIED_REFERENCE_REQUIRES_REVIEW"

        return result

    classification = classify_reference_value(
        predicted_value,
        profile=profile,
        canonical_unit=group["canonical_unit"],
        forecast_origin=origin,
    )

    if classification["reference_available"]:
        result["reference_status"] = "REFERENCE_AVAILABLE"

        result["reference_classification"] = classification["classification"]

    return result


def assess_uncertainty(
    *,
    predicted_value: float,
    group: dict[str, Any],
    calibration_group: dict[str, Any] | None,
    calibration_as_of,
    forecast_origin,
) -> dict[str, Any]:
    """Attach uncertainty only when compatible evidence exists."""

    unavailable = {
        "interval_available": False,
        "interval_status": "UNCERTAINTY_UNAVAILABLE",
        "lower_bound": None,
        "upper_bound": None,
        "requested_coverage": None,
        "coverage_verified": False,
    }

    if calibration_group is None:
        return unavailable

    for field in (
        "family",
        "canonical_unit",
        "selected_model",
        "selected_strategy",
    ):
        if calibration_group.get(field) != group.get(field):
            raise ValueError(f"Uncertainty group identity mismatch: {field}")

    unavailable["requested_coverage"] = calibration_group.get("requested_coverage")

    if calibration_group.get("interval_available") is not True:
        unavailable["interval_status"] = calibration_group.get(
            "calibration_status",
            "UNCERTAINTY_UNAVAILABLE",
        )

        return unavailable

    if parse_timestamp(calibration_as_of) > parse_timestamp(forecast_origin):
        unavailable["interval_status"] = "CALIBRATION_UNAVAILABLE_AT_ORIGIN"

        return unavailable

    return build_prediction_interval(
        predicted_value,
        calibration_group,
    )


def build_timeline_point(
    *,
    sensor: dict[str, Any],
    horizon_seconds: int,
    forecast_origin,
    capability_group: dict[str, Any] | None,
    predictions: dict,
    profile: dict[str, Any] | None,
    calibration_group: dict[str, Any] | None,
    calibration_as_of,
    maximum_reference_age_days: int,
) -> dict[str, Any]:
    """Build one explicit future-target record."""

    origin = parse_timestamp(forecast_origin)

    target_at = origin + timedelta(seconds=horizon_seconds)

    key = (
        sensor["zone_id"],
        sensor["sensor_instance_id"],
        horizon_seconds,
    )

    point = {
        "zone_id": sensor["zone_id"],
        "sensor_instance_id": sensor["sensor_instance_id"],
        "family": sensor["family"],
        "canonical_unit": sensor["canonical_unit"],
        "forecast_origin": origin.isoformat(),
        "target_at": target_at.isoformat(),
        "horizon_seconds": horizon_seconds,
        "forecast_status": "UNTESTED_HORIZON",
        "research_test_status": None,
        "selected_strategy": None,
        "selected_model": None,
        "predicted_value": None,
        "forecast_available": False,
        "historical_mae": None,
        "historical_rmse": None,
        "reference_status": "NOT_ASSESSED",
        "reference_thresholds": None,
        "reference_classification": None,
        "interval_status": "NOT_ASSESSED",
        "interval_available": False,
        "lower_bound": None,
        "upper_bound": None,
        "coverage_verified": False,
        "landslide_probability": None,
        "landslide_risk_status": "NOT_VALIDATED",
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    if capability_group is None:
        return point

    point.update(
        {
            "research_test_status": capability_group["test_status"],
            "selected_model": capability_group.get("selected_model"),
            "selected_strategy": capability_group.get("selected_strategy"),
            "historical_mae": capability_group.get("mae"),
            "historical_rmse": capability_group.get("rmse"),
        }
    )

    if capability_group["test_status"] != PASSED:
        point["forecast_status"] = "BLOCKED_BY_RESEARCH_SCREEN"

        return point

    if key not in predictions:
        point["forecast_status"] = "NO_ARCHIVED_PREDICTION"

        return point

    predicted_value = predictions[key]

    if predicted_value is None:
        point["forecast_status"] = "PREDICTION_UNAVAILABLE"

        return point

    predicted_value = finite_number(
        predicted_value,
        "Predicted value",
    )

    try:
        validate_physical_value(
            family=sensor["family"],
            unit=sensor["canonical_unit"],
            value=predicted_value,
        )
    except ValueError:
        point["forecast_status"] = "INVALID_PREDICTED_RANGE"

        return point

    point["predicted_value"] = predicted_value

    point["forecast_available"] = True

    point["forecast_status"] = "ARCHIVED_RESEARCH_PREDICTION"

    point.update(
        assess_reference(
            predicted_value=predicted_value,
            group=capability_group,
            profile=profile,
            forecast_origin=origin,
            maximum_reference_age_days=(maximum_reference_age_days),
        )
    )

    point.update(
        assess_uncertainty(
            predicted_value=predicted_value,
            group=capability_group,
            calibration_group=calibration_group,
            calibration_as_of=calibration_as_of,
            forecast_origin=origin,
        )
    )

    return point


def build_environmental_timeline(
    *,
    capability: dict[str, Any],
    threshold_report: dict[str, Any],
    uncertainty_report: dict[str, Any],
    prediction_records,
    forecast_origin,
    requested_horizons: list[int] | None = None,
    maximum_reference_age_days: int = 7,
) -> dict[str, Any]:
    """Compose date-wise archived research predictions."""

    validate_research_context(
        capability,
        threshold_report,
        uncertainty_report,
    )

    if type(maximum_reference_age_days) is not int or maximum_reference_age_days <= 0:
        raise ValueError("Maximum reference age must be positive")

    origin = parse_timestamp(forecast_origin)

    horizons = normalize_horizons(
        capability["planned_horizons_seconds"] if requested_horizons is None else requested_horizons
    )

    capability_index = index_capability(capability)

    reference_index = index_reference_profiles(threshold_report)

    uncertainty_index = index_uncertainty(uncertainty_report)

    predictions = load_predictions_at_origin(
        prediction_records,
        forecast_origin=origin,
        capability_index=capability_index,
    )

    timeline = []

    all_points = []

    for horizon in horizons:
        points = []

        for sensor in capability["sensors"]:
            key = (
                *sensor_key(sensor),
                horizon,
            )

            point = build_timeline_point(
                sensor=sensor,
                horizon_seconds=horizon,
                forecast_origin=origin,
                capability_group=(capability_index.get(key)),
                predictions=predictions,
                profile=reference_index.get(sensor_key(sensor)),
                calibration_group=(uncertainty_index.get(key)),
                calibration_as_of=uncertainty_report["as_of"],
                maximum_reference_age_days=(maximum_reference_age_days),
            )

            points.append(point)

            all_points.append(point)

        available = sum(point["forecast_available"] for point in points)

        timeline.append(
            {
                "target_at": (origin + timedelta(seconds=horizon)).isoformat(),
                "horizon_seconds": horizon,
                "horizon_hours": horizon / 3600,
                "expected_sensors": len(points),
                "available_predictions": available,
                "unavailable_predictions": (len(points) - available),
                "landslide_risk_status": "NOT_VALIDATED",
                "sensors": points,
            }
        )

    return {
        "timeline_version": TIMELINE_VERSION,
        "data_purpose": "RESEARCH",
        "assessment_context": ("RETROSPECTIVE_POST_TEST_REVIEW"),
        "source_id": threshold_report["source_id"],
        "parent_dataset_sha256": capability["parent_dataset_sha256"],
        "selection_report_sha256": capability["selection_report_sha256"],
        "source_test_report_sha256": capability["source_test_report_sha256"],
        "forecast_origin": origin.isoformat(),
        "requested_horizons_seconds": horizons,
        "maximum_requested_horizon_seconds": max(horizons),
        "maximum_reference_age_days": (maximum_reference_age_days),
        "sensor_count": len(capability["sensors"]),
        "timeline_target_count": len(timeline),
        "total_forecast_points": len(all_points),
        "available_forecast_points": sum(point["forecast_available"] for point in all_points),
        "available_reference_classifications": sum(
            point["reference_classification"] is not None for point in all_points
        ),
        "available_intervals": sum(point["interval_available"] for point in all_points),
        "forecast_status_counts": dict(Counter(point["forecast_status"] for point in all_points)),
        "reference_status_counts": dict(Counter(point["reference_status"] for point in all_points)),
        "new_forecasts_generated": False,
        "archived_predictions_used": True,
        "actual_values_used_for_timeline": False,
        "capability_screen_applied_post_test": True,
        "models_retrained": False,
        "landslide_prediction_validated": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "timeline": timeline,
    }


def main() -> None:
    """Compose a verified retrospective research timeline."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 environmental forecast timeline"))

    parser.add_argument(
        "--capability-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--threshold-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--uncertainty-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--test-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--test-report-sha256",
        required=True,
    )

    parser.add_argument(
        "--forecast-origin",
        required=True,
    )

    parser.add_argument(
        "--horizons",
        nargs="+",
        type=int,
    )

    parser.add_argument(
        "--maximum-reference-age-days",
        type=int,
        default=7,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    capability = read_report(args.capability_report)

    thresholds = read_report(args.threshold_report)

    uncertainty = read_report(args.uncertainty_report)

    test = load_verified_test_report(
        args.test_report,
        args.test_report_sha256,
    )

    capability_hash = file_sha256(args.capability_report)

    if uncertainty.get("source_capability_sha256") != capability_hash:
        raise ValueError("Capability report checksum mismatch")

    if capability.get("source_test_report_sha256") != args.test_report_sha256.lower():
        raise ValueError("Capability test identity mismatch")

    if capability.get("source_test_prediction_sha256") != test["test_prediction_sha256"]:
        raise ValueError("Capability prediction identity mismatch")

    if capability.get("parent_dataset_sha256") != test["parent_dataset_sha256"]:
        raise ValueError("Capability dataset identity mismatch")

    if capability.get("selection_report_sha256") != test["selection_report_sha256"]:
        raise ValueError("Capability selection identity mismatch")

    if thresholds.get("split_manifest_sha256") != test["split_manifest_sha256"]:
        raise ValueError("Threshold split identity mismatch")

    prediction_path = args.test_report.parent / test["test_prediction_file"]

    report = build_environmental_timeline(
        capability=capability,
        threshold_report=thresholds,
        uncertainty_report=uncertainty,
        prediction_records=read_jsonl(prediction_path),
        forecast_origin=args.forecast_origin,
        requested_horizons=args.horizons,
        maximum_reference_age_days=(args.maximum_reference_age_days),
    )

    report["source_capability_sha256"] = capability_hash

    report["source_threshold_sha256"] = file_sha256(args.threshold_report)

    report["source_uncertainty_sha256"] = file_sha256(args.uncertainty_report)

    report["source_prediction_sha256"] = test["test_prediction_sha256"]

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open(
        "x",
        encoding="utf-8",
    ) as stream:
        json.dump(
            report,
            stream,
            indent=4,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {key: value for key, value in report.items() if key != "timeline"}

    print(json.dumps(summary, indent=4))

    print(f"Research environmental timeline: {args.output}")


if __name__ == "__main__":
    main()
