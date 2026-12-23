"""Combine supported sensor forecasts with descriptive thresholds."""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from components.c3_forecasting.operational_forecast_ledger import (
    verify_document,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
    validate_prediction,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

OUTLOOK_VERSION = "environmental-forecast-outlook-1.0.0"

IDENTITY_FIELDS = (
    "zone_id",
    "sensor_instance_id",
    "family",
    "canonical_unit",
    "calibration_version",
)


def finite_number(value) -> float:
    """Require a finite numeric value."""

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("A finite numeric value is required")

    return float(value)


def sensor_identity(row: dict) -> tuple:
    """Identify a sensor and its measurement contract."""

    return tuple(row[field] for field in IDENTITY_FIELDS)


def utc_datetime(value: datetime) -> datetime:
    """Require a timezone-aware datetime."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required")

    return value.astimezone(UTC)


def compare_threshold(
    *,
    predicted_value: float,
    lower_bound: float,
    upper_bound: float,
    threshold_value: float,
) -> dict:
    """Compare a point forecast and interval against one percentile."""

    predicted_value = finite_number(predicted_value)

    lower_bound = finite_number(lower_bound)

    upper_bound = finite_number(upper_bound)

    threshold_value = finite_number(threshold_value)

    if not lower_bound <= predicted_value <= upper_bound:
        raise ValueError("Prediction is outside its declared interval")

    if predicted_value > threshold_value:
        point_relation = "ABOVE"

    elif predicted_value < threshold_value:
        point_relation = "BELOW"

    else:
        point_relation = "EQUAL"

    if lower_bound > threshold_value:
        interval_relation = "ENTIRE_INTERVAL_ABOVE"

    elif upper_bound < threshold_value:
        interval_relation = "ENTIRE_INTERVAL_BELOW"

    elif lower_bound == upper_bound == threshold_value:
        interval_relation = "INTERVAL_EQUALS_THRESHOLD"

    else:
        interval_relation = "INTERVAL_OVERLAPS_THRESHOLD"

    return {
        "threshold_value": threshold_value,
        "point_relation": point_relation,
        "interval_relation": interval_relation,
        "predicted_minus_threshold": (predicted_value - threshold_value),
        "landslide_probability_established": False,
    }


def unique_index(
    rows,
    key_function,
) -> dict:
    """Build an index without silently replacing duplicate identities."""

    index = {}

    for row in rows:
        key = key_function(row)

        if key in index:
            raise ValueError(f"Duplicate report identity: {key}")

        index[key] = row

    return index


def verify_input_reports(
    *,
    champion_report: dict,
    capability_report: dict,
    uncertainty_report: dict,
    threshold_report: dict,
    snapshot: dict,
) -> None:
    """Validate report integrity and parent relationships."""

    verify_document(
        champion_report,
        "champion_selection_sha256",
    )

    verify_document(
        capability_report,
        "capability_report_sha256",
    )

    verify_document(
        uncertainty_report,
        "uncertainty_report_sha256",
    )

    verify_document(
        threshold_report,
        "threshold_report_sha256",
    )

    verify_document(
        snapshot,
        "snapshot_sha256",
    )

    expected_source = champion_report["source_origin"]

    for document in (
        capability_report,
        uncertainty_report,
        threshold_report,
        snapshot,
    ):
        if document["source_origin"] != expected_source:
            raise ValueError("Report source mismatch")

    snapshot_sha256 = champion_report["snapshot_sha256"]

    for document in (
        capability_report,
        uncertainty_report,
        snapshot,
    ):
        if document["snapshot_sha256"] != snapshot_sha256:
            raise ValueError("Snapshot identity mismatch")

    expected_origin = parse_timestamp(champion_report["forecast_origin"])

    for document in (
        capability_report,
        uncertainty_report,
        snapshot,
    ):
        if parse_timestamp(document["forecast_origin"]) != expected_origin:
            raise ValueError("Forecast origin mismatch")

    if (
        capability_report["parent_champion_selection_sha256"]
        != champion_report["champion_selection_sha256"]
    ):
        raise ValueError("Capability champion parent mismatch")

    if (
        capability_report["parent_uncertainty_report_sha256"]
        != uncertainty_report["uncertainty_report_sha256"]
    ):
        raise ValueError("Capability uncertainty parent mismatch")

    expected_inference = champion_report["parent_inference_report_sha256"]

    for document in (
        capability_report,
        uncertainty_report,
    ):
        if document["parent_inference_report_sha256"] != expected_inference:
            raise ValueError("Original inference parent mismatch")

    if threshold_report["registry_sha256"] != snapshot["registry_sha256"]:
        raise ValueError("Threshold registry does not match forecast registry")

    if not threshold_report.get("descriptive_environmental_thresholds_only"):
        raise ValueError("Unsupported threshold report type")


def capability_index(
    capability_report: dict,
) -> dict:
    """Index exact supported prediction identities."""

    indexed = {}

    for sensor in capability_report.get(
        "sensors",
        [],
    ):
        identity = sensor_identity(sensor)

        for assessment in sensor.get(
            "horizon_assessments",
            [],
        ):
            prediction_id = assessment["prediction_id"]

            if prediction_id in indexed:
                raise ValueError("Duplicate capability prediction identity")

            indexed[prediction_id] = (
                identity,
                assessment,
            )

    return indexed


def selected_predictions(
    champion_report: dict,
) -> list[dict]:
    """Extract only selected champion predictions."""

    projection = champion_report.get("champion_projection")

    expected_count = champion_report["selected_champion_count"]

    if projection is None:
        if expected_count != 0:
            raise ValueError("Selected champion projection is missing")

        return []

    verify_document(
        projection,
        "inference_report_sha256",
    )

    for field in (
        "source_origin",
        "forecast_origin",
        "snapshot_sha256",
    ):
        if projection[field] != champion_report[field]:
            raise ValueError(f"Champion projection mismatch: {field}")

    predictions = projection["predictions"]

    if len(predictions) != expected_count:
        raise ValueError("Selected champion count mismatch")

    unique_index(
        predictions,
        lambda prediction: prediction["prediction_id"],
    )

    unique_index(
        predictions,
        lambda prediction: (
            sensor_identity(prediction),
            prediction["horizon_seconds"],
            prediction["target_at"],
        ),
    )

    for prediction in predictions:
        validate_prediction(
            prediction,
            projection,
        )

    return predictions


def build_outlook_row(
    *,
    prediction: dict,
    capability_entry: tuple | None,
    interval: dict | None,
    threshold: dict | None,
    threshold_report: dict,
    forecast_origin: datetime,
    as_of: datetime,
    max_forecast_age_seconds: int,
    timezone: ZoneInfo,
) -> dict:
    """Build one date-wise environmental comparison."""

    prediction_id = prediction["prediction_id"]

    target_at = parse_timestamp(prediction["target_at"])

    target_local = target_at.astimezone(timezone)

    predicted_value = finite_number(prediction["predicted_value"])

    identity = sensor_identity(prediction)

    reasons = []

    if target_at <= as_of:
        reasons.append("FORECAST_TARGET_ALREADY_MATURED")

    forecast_age = (as_of - forecast_origin).total_seconds()

    if forecast_age > max_forecast_age_seconds:
        reasons.append("STALE_FORECAST_ORIGIN")

    if capability_entry is None:
        reasons.append("CAPABILITY_ASSESSMENT_MISSING")

    else:
        assessed_identity, assessment = capability_entry

        if assessed_identity != identity:
            raise ValueError("Capability sensor identity mismatch")

        if assessment["model_id"] != prediction["model_id"]:
            raise ValueError("Capability model identity mismatch")

        if assessment["horizon_seconds"] != prediction["horizon_seconds"]:
            raise ValueError("Capability horizon mismatch")

        if parse_timestamp(assessment["target_at"]) != target_at:
            raise ValueError("Capability target timestamp mismatch")

        if not (
            assessment.get("development_evidence_supported") is True
            and assessment.get("currently_available") is True
        ):
            reasons.append("FORECAST_CAPABILITY_NOT_SUPPORTED")

    lower_bound = None
    upper_bound = None
    nominal_coverage = None

    if interval is None or interval.get("interval_calibrated") is not True:
        reasons.append("CALIBRATED_INTERVAL_UNAVAILABLE")

    else:
        if sensor_identity(interval) != identity:
            raise ValueError("Interval sensor identity mismatch")

        if interval["model_id"] != prediction["model_id"]:
            raise ValueError("Interval model identity mismatch")

        if interval["horizon_seconds"] != prediction["horizon_seconds"]:
            raise ValueError("Interval horizon mismatch")

        if parse_timestamp(interval["target_at"]) != target_at:
            raise ValueError("Interval target mismatch")

        if finite_number(interval["predicted_value"]) != predicted_value:
            raise ValueError("Interval prediction value mismatch")

        lower_bound = finite_number(interval["lower_bound"])

        upper_bound = finite_number(interval["upper_bound"])

        nominal_coverage = finite_number(interval["nominal_coverage"])

        if not 0 < nominal_coverage < 1:
            raise ValueError("Invalid nominal interval coverage")

        if not lower_bound <= predicted_value <= upper_bound:
            raise ValueError("Invalid calibrated interval")

    threshold_cutoff = parse_timestamp(threshold_report["learned_as_of"])

    if threshold_cutoff > forecast_origin:
        reasons.append("THRESHOLD_EVIDENCE_POSTDATES_FORECAST")

    if (
        threshold is None
        or threshold.get("thresholds_learned") is not True
        or not threshold.get("thresholds")
    ):
        reasons.append("ENVIRONMENTAL_THRESHOLDS_UNAVAILABLE")

    else:
        verify_document(
            threshold,
            "sensor_threshold_sha256",
        )

        if sensor_identity(threshold) != identity:
            raise ValueError("Threshold sensor identity mismatch")

        if threshold["source_origin"] != prediction["source_origin"]:
            raise ValueError("Threshold source mismatch")

        if threshold.get("constant_history"):
            reasons.append("CONSTANT_HISTORY_REQUIRES_REVIEW")

        latest_observed_at = parse_timestamp(threshold["latest_observed_at"])

        if latest_observed_at > threshold_cutoff:
            raise ValueError("Threshold includes future observation evidence")

        evidence_age = (forecast_origin - latest_observed_at).total_seconds()

        max_age = threshold_report["policy"]["maximum_latest_age_seconds"]

        if evidence_age > max_age:
            reasons.append("STALE_THRESHOLD_EVIDENCE")

    comparisons = []

    if not reasons:
        seen_quantiles = set()

        for entry in threshold["thresholds"]:
            level = finite_number(entry["quantile"])

            if not 0 < level < 1:
                raise ValueError("Invalid environmental percentile")

            if level in seen_quantiles:
                raise ValueError("Duplicate environmental percentile")

            seen_quantiles.add(level)

            comparisons.append(
                {
                    "quantile": level,
                    **compare_threshold(
                        predicted_value=predicted_value,
                        lower_bound=lower_bound,
                        upper_bound=upper_bound,
                        threshold_value=entry["value"],
                    ),
                }
            )

        comparisons.sort(key=lambda item: item["quantile"])

        values = [item["threshold_value"] for item in comparisons]

        if values != sorted(values):
            raise ValueError("Environmental thresholds must be monotonic")

    row = {
        **{field: prediction[field] for field in IDENTITY_FIELDS},
        "prediction_id": prediction_id,
        "source_origin": prediction["source_origin"],
        "model_id": prediction["model_id"],
        "forecast_origin": forecast_origin.isoformat(),
        "target_at": target_at.isoformat(),
        "target_local": target_local.isoformat(),
        "local_date": target_local.date().isoformat(),
        "horizon_seconds": prediction["horizon_seconds"],
        "predicted_value": predicted_value,
        "lower_bound": lower_bound,
        "upper_bound": upper_bound,
        "nominal_interval_coverage": nominal_coverage,
        "status": (
            "ENVIRONMENTAL_COMPARISON_AVAILABLE"
            if comparisons
            else "ENVIRONMENTAL_COMPARISON_UNAVAILABLE"
        ),
        "threshold_comparisons": comparisons,
        "unavailability_reasons": reasons,
        "sensor_threshold_sha256": (
            threshold.get("sensor_threshold_sha256") if threshold is not None else None
        ),
        "descriptive_comparison_available": bool(comparisons),
        "landslide_probability": None,
        "landslide_risk_level": None,
        "production_approval": False,
    }

    row["outlook_row_sha256"] = canonical_sha256(row)

    return row


def build_environmental_outlook(
    *,
    champion_report: dict,
    capability_report: dict,
    uncertainty_report: dict,
    threshold_report: dict,
    snapshot: dict,
    as_of: datetime,
    timezone_name: str = "Asia/Colombo",
) -> dict:
    """Generate date-wise environmental forecast context."""

    verify_input_reports(
        champion_report=champion_report,
        capability_report=capability_report,
        uncertainty_report=uncertainty_report,
        threshold_report=threshold_report,
        snapshot=snapshot,
    )

    as_of = utc_datetime(as_of)

    timezone = ZoneInfo(timezone_name)

    forecast_origin = parse_timestamp(champion_report["forecast_origin"])

    assessed_at = parse_timestamp(capability_report["assessed_as_of"])

    if as_of < forecast_origin:
        raise ValueError("Outlook cutoff precedes forecast origin")

    if assessed_at > as_of:
        raise ValueError("Future capability assessment cannot be used")

    if parse_timestamp(threshold_report["learned_as_of"]) > as_of:
        raise ValueError("Future threshold evidence cannot be used")

    if parse_timestamp(uncertainty_report["calibration_cutoff"]) > forecast_origin:
        raise ValueError("Uncertainty evidence postdates forecast origin")

    maximum_age = capability_report["capability_policy"]["maximum_forecast_age_seconds"]

    if isinstance(maximum_age, bool) or not isinstance(maximum_age, int) or maximum_age <= 0:
        raise ValueError("Invalid forecast freshness policy")

    predictions = selected_predictions(champion_report)

    capabilities = capability_index(capability_report)

    intervals = unique_index(
        uncertainty_report.get(
            "prediction_intervals",
            [],
        ),
        lambda entry: entry["prediction_id"],
    )

    thresholds = unique_index(
        threshold_report.get(
            "sensors",
            [],
        ),
        sensor_identity,
    )

    rows = []

    for prediction in predictions:
        identity = sensor_identity(prediction)

        prediction_id = prediction["prediction_id"]

        rows.append(
            build_outlook_row(
                prediction=prediction,
                capability_entry=capabilities.get(prediction_id),
                interval=intervals.get(prediction_id),
                threshold=thresholds.get(identity),
                threshold_report=threshold_report,
                forecast_origin=forecast_origin,
                as_of=as_of,
                max_forecast_age_seconds=maximum_age,
                timezone=timezone,
            )
        )

    rows.sort(
        key=lambda row: (
            row["zone_id"],
            parse_timestamp(row["target_at"]),
            row["sensor_instance_id"],
            row["prediction_id"],
        )
    )

    available = [row for row in rows if row["descriptive_comparison_available"]]

    daily_groups = defaultdict(list)

    for row in rows:
        daily_groups[
            (
                row["zone_id"],
                row["local_date"],
            )
        ].append(row)

    daily_timeline = []

    for (
        zone_id,
        date,
    ), group in sorted(daily_groups.items()):
        available_group = [row for row in group if row["descriptive_comparison_available"]]

        daily_timeline.append(
            {
                "zone_id": zone_id,
                "local_date": date,
                "forecast_point_count": len(group),
                "comparison_available_count": len(available_group),
                "comparison_unavailable_count": (len(group) - len(available_group)),
                "supported_comparison_horizons_seconds": (
                    sorted({row["horizon_seconds"] for row in available_group})
                ),
                "forecast_points": group,
                "continuous_daily_coverage_verified": False,
                "landslide_probability": None,
                "landslide_risk_level": None,
            }
        )

    available_horizons = sorted({row["horizon_seconds"] for row in available})

    if not rows:
        status = "NO_CHAMPION_FORECASTS"

    elif not available:
        status = "NO_SUPPORTED_ENVIRONMENTAL_COMPARISONS"

    elif len(available) < len(rows):
        status = "PARTIAL_ENVIRONMENTAL_OUTLOOK"

    else:
        status = "ENVIRONMENTAL_OUTLOOK_AVAILABLE"

    report = {
        "outlook_version": OUTLOOK_VERSION,
        "status": status,
        "source_origin": champion_report["source_origin"],
        "forecast_origin": forecast_origin.isoformat(),
        "outlook_as_of": as_of.isoformat(),
        "timezone": timezone_name,
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "registry_sha256": snapshot["registry_sha256"],
        "parent_champion_selection_sha256": (champion_report["champion_selection_sha256"]),
        "parent_capability_report_sha256": (capability_report["capability_report_sha256"]),
        "parent_uncertainty_report_sha256": (uncertainty_report["uncertainty_report_sha256"]),
        "parent_threshold_report_sha256": (threshold_report["threshold_report_sha256"]),
        "threshold_evidence_cutoff": (threshold_report["learned_as_of"]),
        "input_forecast_count": len(rows),
        "available_comparison_count": len(available),
        "unavailable_comparison_count": (len(rows) - len(available)),
        "zone_count": len({row["zone_id"] for row in rows}),
        "daily_group_count": len(daily_timeline),
        "available_horizons_seconds": (available_horizons),
        "maximum_available_horizon_seconds": (
            max(available_horizons) if available_horizons else None
        ),
        "daily_timeline": daily_timeline,
        "dynamic_horizon_enabled": True,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "continuous_coverage_verified": False,
        "environmental_outlook_generated": bool(available),
        "empirical_interval_coverage_verified": False,
        "landslide_predictions_generated": False,
        "risk_classification_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["outlook_report_sha256"] = canonical_sha256(report)

    return report


def read_json(
    path: Path,
) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=("Generate date-wise environmental forecast outlook")
    )

    parser.add_argument(
        "--champion-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--capability-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--uncertainty-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--threshold-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--snapshot",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--timezone",
        default="Asia/Colombo",
    )

    parser.add_argument(
        "--as-of",
        default=None,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    report = build_environmental_outlook(
        champion_report=read_json(args.champion_report),
        capability_report=read_json(args.capability_report),
        uncertainty_report=read_json(args.uncertainty_report),
        threshold_report=read_json(args.threshold_report),
        snapshot=read_json(args.snapshot),
        as_of=(datetime.now(UTC) if args.as_of is None else parse_timestamp(args.as_of)),
        timezone_name=args.timezone,
    )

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
            ensure_ascii=False,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {key: value for key, value in report.items() if key != "daily_timeline"}

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Environmental forecast outlook: {args.output}")


if __name__ == "__main__":
    main()
