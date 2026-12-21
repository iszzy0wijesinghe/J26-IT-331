"""Assess evidence-supported development forecast horizons for C3."""

import argparse
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.operational_forecast_ledger import (
    verify_document,
)
from components.c3_forecasting.operational_forecast_timeline import (
    build_operational_forecast_timeline,
    describe_horizon,
    parse_timestamp,
    require_finite_number,
    require_positive_integer,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.operational_performance_monitor import (
    STABLE,
)
from components.c3_forecasting.operational_uncertainty_calibration import (
    CALIBRATED,
    calibration_group_key,
)

CAPABILITY_VERSION = "operational-forecast-capability-1.0.0"

SUPPORTED = "DEVELOPMENT_EVIDENCE_SUPPORTED"

UNSUPPORTED = "INSUFFICIENT_CAPABILITY_EVIDENCE"

DEFAULT_POLICY = {
    "minimum_calibration_samples": 30,
    "minimum_monitoring_samples": 20,
    "minimum_actual_coverage": 0.90,
    "minimum_nominal_interval_coverage": 0.90,
    "minimum_persistence_skill": 0.01,
    "maximum_monitor_age_seconds": 86400,
    "maximum_forecast_age_seconds": 3600,
}


def validate_capability_policy(
    policy: dict,
) -> None:
    """Validate configurable development capability requirements."""

    for field in (
        "minimum_calibration_samples",
        "minimum_monitoring_samples",
        "maximum_monitor_age_seconds",
        "maximum_forecast_age_seconds",
    ):
        require_positive_integer(
            policy[field],
            field,
        )

    for field in (
        "minimum_actual_coverage",
        "minimum_nominal_interval_coverage",
    ):
        value = require_finite_number(
            policy[field],
            field,
        )

        if not 0.0 < value <= 1.0:
            raise ValueError(f"Invalid capability policy: {field}")

    skill = require_finite_number(
        policy["minimum_persistence_skill"],
        "Minimum persistence skill",
    )

    if not 0.0 < skill <= 1.0:
        raise ValueError("Minimum persistence skill must be positive")


def verify_capability_inputs(
    *,
    champion_report: dict,
    uncertainty_report: dict,
    performance_report: dict,
) -> None:
    """Check input integrity and cross-report identities."""

    verify_document(
        champion_report,
        "champion_selection_sha256",
    )

    verify_document(
        uncertainty_report,
        "uncertainty_report_sha256",
    )

    verify_document(
        performance_report,
        "performance_monitor_sha256",
    )

    if champion_report["selection_version"] != "operational-champion-selection-1.0.0":
        raise ValueError("Unsupported champion report version")

    if uncertainty_report["uncertainty_version"] != "operational-uncertainty-calibration-1.0.0":
        raise ValueError("Unsupported uncertainty report version")

    if performance_report["monitor_version"] != "operational-performance-monitor-1.0.0":
        raise ValueError("Unsupported performance report version")

    for report in (
        champion_report,
        uncertainty_report,
        performance_report,
    ):
        if report.get("production_approval") is not False:
            raise ValueError("Unexpected production authorization")

        if report["source_origin"] != champion_report["source_origin"]:
            raise ValueError("Capability source mismatch")

    if (
        champion_report["parent_inference_report_sha256"]
        != uncertainty_report["parent_inference_report_sha256"]
    ):
        raise ValueError("Capability inference parent mismatch")

    if champion_report["snapshot_sha256"] != uncertainty_report["snapshot_sha256"]:
        raise ValueError("Capability snapshot mismatch")

    if parse_timestamp(champion_report["forecast_origin"]) != parse_timestamp(
        uncertainty_report["forecast_origin"]
    ):
        raise ValueError("Capability forecast origin mismatch")

    if parse_timestamp(uncertainty_report["calibration_cutoff"]) > parse_timestamp(
        champion_report["forecast_origin"]
    ):
        raise ValueError("Uncertainty calibration uses a future cutoff")

    projection = champion_report["champion_projection"]

    build_operational_forecast_timeline(projection)

    if (
        projection["parent_original_inference_report_sha256"]
        != champion_report["parent_inference_report_sha256"]
    ):
        raise ValueError("Champion projection parent mismatch")

    if projection["snapshot_sha256"] != champion_report["snapshot_sha256"]:
        raise ValueError("Champion projection snapshot mismatch")

    if projection["source_origin"] != champion_report["source_origin"]:
        raise ValueError("Champion projection source mismatch")

    if parse_timestamp(projection["forecast_origin"]) != parse_timestamp(
        champion_report["forecast_origin"]
    ):
        raise ValueError("Champion projection origin mismatch")

    if len(projection["predictions"]) != champion_report["selected_champion_count"]:
        raise ValueError("Selected champion count mismatch")

    if len(champion_report["decisions"]) != champion_report["selection_group_count"]:
        raise ValueError("Champion decision count mismatch")


def build_interval_index(
    uncertainty_report: dict,
) -> dict:
    """Index independent uncertainty records by prediction identity."""

    result = {}

    intervals = uncertainty_report["prediction_intervals"]

    if len(intervals) != uncertainty_report["input_prediction_count"]:
        raise ValueError("Uncertainty prediction count mismatch")

    for interval in intervals:
        prediction_id = interval["prediction_id"]

        if prediction_id in result:
            raise ValueError("Duplicate uncertainty prediction identity")

        result[prediction_id] = interval

    return result


def build_monitoring_index(
    performance_report: dict,
) -> dict:
    """Index monitored groups by exact forecast contract."""

    groups = performance_report["groups"]

    if len(groups) != performance_report["monitoring_group_count"]:
        raise ValueError("Monitoring group count mismatch")

    result = {}

    for group in groups:
        verify_document(
            group,
            "monitoring_group_sha256",
        )

        key = calibration_group_key(group)

        if key in result:
            raise ValueError("Duplicate monitoring group")

        result[key] = group

    return result


def evaluate_uncertainty_support(
    *,
    prediction: dict,
    interval: dict | None,
    policy: dict,
) -> list[str]:
    """Check whether a forecast has sufficient interval evidence."""

    if interval is None:
        return ["UNCERTAINTY_RECORD_MISSING"]

    if calibration_group_key(interval) != calibration_group_key(prediction):
        raise ValueError("Uncertainty forecast contract mismatch")

    for field in (
        "forecast_origin",
        "target_at",
        "predicted_value",
    ):
        if interval[field] != prediction[field]:
            raise ValueError(f"Uncertainty prediction mismatch: {field}")

    reasons = []

    if interval["status"] != CALIBRATED or interval["interval_calibrated"] is not True:
        reasons.append("PREDICTION_INTERVAL_NOT_CALIBRATED")

        return reasons

    if interval["calibration_sample_count"] < policy["minimum_calibration_samples"]:
        reasons.append("INSUFFICIENT_CALIBRATION_SAMPLES")

    if interval["nominal_coverage"] < policy["minimum_nominal_interval_coverage"]:
        reasons.append("INSUFFICIENT_NOMINAL_INTERVAL_COVERAGE")

    lower = require_finite_number(
        interval["lower_bound"],
        "Interval lower bound",
    )

    upper = require_finite_number(
        interval["upper_bound"],
        "Interval upper bound",
    )

    predicted = require_finite_number(
        prediction["predicted_value"],
        "Predicted value",
    )

    if not lower <= predicted <= upper:
        raise ValueError("Prediction lies outside its calibrated interval")

    return reasons


def evaluate_monitoring_support(
    *,
    group: dict | None,
    monitoring_time,
    forecast_origin,
    policy: dict,
) -> list[str]:
    """Check monitoring evidence known by the forecast origin."""

    if group is None:
        return ["MODEL_MONITORING_EVIDENCE_MISSING"]

    if monitoring_time > forecast_origin:
        return ["MONITORING_EVIDENCE_AFTER_FORECAST_ORIGIN"]

    age_seconds = (forecast_origin - monitoring_time).total_seconds()

    if age_seconds > policy["maximum_monitor_age_seconds"]:
        return ["MONITORING_EVIDENCE_STALE"]

    reasons = []

    if group["status"] != STABLE or group["drift_review_required"] is not False:
        reasons.append("MODEL_PERFORMANCE_NOT_STABLE")

    for name in (
        "reference_window",
        "recent_window",
    ):
        window = group[name]

        prefix = name.upper()

        if window["verified_actual_count"] < policy["minimum_monitoring_samples"]:
            reasons.append(f"{prefix}_INSUFFICIENT_SAMPLES")

        coverage = window["actual_coverage"]

        if coverage is None or coverage < policy["minimum_actual_coverage"]:
            reasons.append(f"{prefix}_INSUFFICIENT_ACTUAL_COVERAGE")

        if (
            window["persistence_comparison_count"] != window["verified_actual_count"]
            or window["verified_actual_count"] == 0
        ):
            reasons.append(f"{prefix}_INCOMPLETE_BASELINE_COMPARISON")

        skill = window["persistence_skill"]

        if skill is None or skill < policy["minimum_persistence_skill"]:
            reasons.append(f"{prefix}_INSUFFICIENT_PERSISTENCE_IMPROVEMENT")

    return reasons


def assess_prediction_capability(
    *,
    prediction: dict,
    interval: dict | None,
    monitoring_group: dict | None,
    monitoring_time,
    as_of,
    policy: dict,
) -> dict:
    """Assess an exact forecast horizon without extrapolation."""

    origin = parse_timestamp(prediction["forecast_origin"])

    target = parse_timestamp(prediction["target_at"])

    evidence_reasons = evaluate_uncertainty_support(
        prediction=prediction,
        interval=interval,
        policy=policy,
    )

    evidence_reasons.extend(
        evaluate_monitoring_support(
            group=monitoring_group,
            monitoring_time=monitoring_time,
            forecast_origin=origin,
            policy=policy,
        )
    )

    availability_reasons = []

    if target <= as_of:
        availability_reasons.append("FORECAST_TARGET_ALREADY_MATURED")

    if origin > as_of:
        availability_reasons.append("FORECAST_ORIGIN_IN_FUTURE")

    if (as_of - origin).total_seconds() > policy["maximum_forecast_age_seconds"]:
        availability_reasons.append("FORECAST_ORIGIN_STALE")

    supported = not evidence_reasons

    available = supported and not availability_reasons

    return {
        "prediction_id": prediction["prediction_id"],
        "model_id": prediction["model_id"],
        "status": (SUPPORTED if supported else UNSUPPORTED),
        "forecast_origin": prediction["forecast_origin"],
        "target_at": prediction["target_at"],
        "horizon_seconds": prediction["horizon_seconds"],
        "horizon_label": describe_horizon(prediction["horizon_seconds"]),
        "development_evidence_supported": supported,
        "currently_available": available,
        "evidence_reasons": evidence_reasons,
        "availability_reasons": availability_reasons,
        "calibration_sample_count": (
            interval["calibration_sample_count"] if interval is not None else 0
        ),
        "empirical_interval_coverage_verified": False,
        "physical_safety_validated": False,
        "production_approval": False,
    }


def build_sensor_summaries(
    assessments: list[dict],
) -> list[dict]:
    """Calculate exact evidence-supported horizons per sensor."""

    grouped = defaultdict(list)

    for assessment in assessments:
        key = (
            assessment["source_origin"],
            assessment["zone_id"],
            assessment["sensor_instance_id"],
            assessment["family"],
            assessment["canonical_unit"],
            assessment["calibration_version"],
        )

        grouped[key].append(assessment)

    summaries = []

    for key in sorted(grouped):
        points = sorted(
            grouped[key],
            key=lambda point: point["horizon_seconds"],
        )

        candidate_horizons = sorted({point["horizon_seconds"] for point in points})

        supported_horizons = sorted(
            {
                point["horizon_seconds"]
                for point in points
                if point["development_evidence_supported"]
            }
        )

        available_horizons = sorted(
            {point["horizon_seconds"] for point in points if point["currently_available"]}
        )

        max_available = max(available_horizons) if available_horizons else None

        summaries.append(
            {
                "source_origin": key[0],
                "zone_id": key[1],
                "sensor_instance_id": key[2],
                "family": key[3],
                "canonical_unit": key[4],
                "calibration_version": key[5],
                "candidate_horizons_seconds": (candidate_horizons),
                "supported_horizons_seconds": (supported_horizons),
                "available_horizons_seconds": (available_horizons),
                "maximum_supported_horizon_seconds": (
                    max(supported_horizons) if supported_horizons else None
                ),
                "maximum_available_horizon_seconds": (max_available),
                "maximum_available_horizon_label": (
                    describe_horizon(max_available) if max_available is not None else None
                ),
                "horizon_assessments": points,
                "continuous_coverage_verified": False,
                "production_approval": False,
            }
        )

    return summaries


def build_zone_summaries(
    sensors: list[dict],
) -> list[dict]:
    """Assess shared exact horizons among participating sensors."""

    grouped = defaultdict(list)

    for sensor in sensors:
        grouped[sensor["zone_id"]].append(sensor)

    summaries = []

    for zone_id in sorted(grouped):
        zone_sensors = grouped[zone_id]

        horizon_sets = [set(sensor["available_horizons_seconds"]) for sensor in zone_sensors]

        shared = sorted(set.intersection(*horizon_sets))

        summaries.append(
            {
                "zone_id": zone_id,
                "participating_sensor_count": len(zone_sensors),
                "participating_sensor_instance_ids": [
                    sensor["sensor_instance_id"] for sensor in zone_sensors
                ],
                "shared_available_horizons_seconds": shared,
                "maximum_shared_horizon_seconds": (max(shared) if shared else None),
                "all_registered_sensors_verified": False,
                "complete_zone_sensor_coverage_verified": False,
                "landslide_forecasting_capability_verified": False,
                "production_approval": False,
            }
        )

    return summaries


def build_operational_capability_report(
    *,
    champion_report: dict,
    uncertainty_report: dict,
    performance_report: dict,
    as_of,
    policy: dict | None = None,
) -> dict:
    """Combine champion, uncertainty and monitoring capability evidence."""

    policy = dict(DEFAULT_POLICY) if policy is None else dict(policy)

    validate_capability_policy(policy)

    verify_capability_inputs(
        champion_report=champion_report,
        uncertainty_report=uncertainty_report,
        performance_report=performance_report,
    )

    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Capability assessment time must be timezone-aware")

    origin = parse_timestamp(champion_report["forecast_origin"])

    monitoring_time = parse_timestamp(performance_report["monitored_as_of"])

    if as_of < origin:
        raise ValueError("Capability assessment precedes forecast origin")

    if monitoring_time > as_of:
        raise ValueError("Monitoring report is after assessment cutoff")

    intervals = build_interval_index(uncertainty_report)

    monitoring_groups = build_monitoring_index(performance_report)

    predictions = {
        prediction["prediction_id"]: prediction
        for prediction in champion_report["champion_projection"]["predictions"]
    }

    used_predictions = set()

    seen_targets = set()

    assessments = []

    for decision in champion_report["decisions"]:
        identity = {
            key: decision[key]
            for key in (
                "source_origin",
                "zone_id",
                "sensor_instance_id",
                "family",
                "canonical_unit",
                "calibration_version",
                "horizon_seconds",
            )
        }

        target_key = tuple(identity.values())

        if target_key in seen_targets:
            raise ValueError("Duplicate capability target decision")

        seen_targets.add(target_key)

        prediction_id = decision["selected_prediction_id"]

        if prediction_id is None:
            assessment = {
                **identity,
                "prediction_id": None,
                "model_id": None,
                "status": "NO_SELECTED_CHAMPION",
                "horizon_label": describe_horizon(identity["horizon_seconds"]),
                "development_evidence_supported": False,
                "currently_available": False,
                "evidence_reasons": ["CHAMPION_SELECTION_UNRESOLVED"],
                "availability_reasons": [],
                "production_approval": False,
            }

            assessments.append(assessment)

            continue

        if prediction_id in used_predictions:
            raise ValueError("Champion forecast reused across decisions")

        prediction = predictions.get(prediction_id)

        if prediction is None:
            raise ValueError("Selected prediction missing from projection")

        for field, expected in identity.items():
            if prediction[field] != expected:
                raise ValueError(f"Champion decision mismatch: {field}")

        used_predictions.add(prediction_id)

        assessment = assess_prediction_capability(
            prediction=prediction,
            interval=intervals.get(prediction_id),
            monitoring_group=monitoring_groups.get(calibration_group_key(prediction)),
            monitoring_time=monitoring_time,
            as_of=as_of,
            policy=policy,
        )

        assessments.append(
            {
                **identity,
                **assessment,
            }
        )

    if used_predictions != set(predictions):
        raise ValueError("Unused selected champion predictions")

    sensors = build_sensor_summaries(assessments)

    zones = build_zone_summaries(sensors)

    supported_count = sum(point["development_evidence_supported"] for point in assessments)

    available_count = sum(point["currently_available"] for point in assessments)

    available_horizons = sorted(
        {point["horizon_seconds"] for point in assessments if point["currently_available"]}
    )

    if not assessments:
        status = "NO_FORECAST_CAPABILITY_CANDIDATES"

    elif not supported_count:
        status = "NO_EVIDENCE_SUPPORTED_HORIZONS"

    elif not available_count:
        status = "NO_CURRENTLY_AVAILABLE_SUPPORTED_HORIZONS"

    elif available_count != len(assessments):
        status = "PARTIAL_DEVELOPMENT_CAPABILITY"

    else:
        status = "DEVELOPMENT_CAPABILITY_AVAILABLE"

    report = {
        "capability_version": CAPABILITY_VERSION,
        "status": status,
        "source_origin": champion_report["source_origin"],
        "forecast_origin": champion_report["forecast_origin"],
        "assessed_as_of": as_of.astimezone(UTC).isoformat(),
        "snapshot_sha256": champion_report["snapshot_sha256"],
        "parent_inference_report_sha256": (champion_report["parent_inference_report_sha256"]),
        "parent_champion_selection_sha256": (champion_report["champion_selection_sha256"]),
        "parent_uncertainty_report_sha256": (uncertainty_report["uncertainty_report_sha256"]),
        "parent_performance_monitor_sha256": (performance_report["performance_monitor_sha256"]),
        "capability_policy": policy,
        "monitoring_available_by_forecast_origin": (monitoring_time <= origin),
        "candidate_target_count": len(assessments),
        "evidence_supported_target_count": supported_count,
        "currently_available_target_count": available_count,
        "sensor_count": len(sensors),
        "zone_count": len(zones),
        "available_horizons_seconds": available_horizons,
        "maximum_available_horizon_seconds": (
            max(available_horizons) if available_horizons else None
        ),
        "sensors": sensors,
        "zones": zones,
        "dynamic_horizon_enabled": True,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "continuous_coverage_verified": False,
        "physical_safety_validated": False,
        "landslide_forecasting_capability_verified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["capability_report_sha256"] = canonical_sha256(report)

    return report


def load_json(path: Path) -> dict:
    """Read a JSON development artifact."""

    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    """Run dynamic development forecast capability assessment."""

    parser = argparse.ArgumentParser(description="GeoNex C3 forecast capability assessment")

    parser.add_argument(
        "--champion-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--uncertainty-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--performance-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--policy",
        type=Path,
        default=None,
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

    report = build_operational_capability_report(
        champion_report=load_json(args.champion_report),
        uncertainty_report=load_json(args.uncertainty_report),
        performance_report=load_json(args.performance_report),
        as_of=(parse_timestamp(args.as_of) if args.as_of is not None else datetime.now(UTC)),
        policy=(load_json(args.policy) if args.policy is not None else None),
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open(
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

    print(
        json.dumps(
            {key: value for key, value in report.items() if key not in ("sensors", "zones")},
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Operational forecast capability: {args.output}")


if __name__ == "__main__":
    main()
