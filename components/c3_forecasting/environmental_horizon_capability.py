"""Research forecasting horizon capability assessment for GeoNex C3."""

import argparse
import hashlib
import json
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

CAPABILITY_VERSION = "environmental-horizon-capability-1.0.0"

PASSED = "MEETS_RESEARCH_TEST_SCREEN"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
ABSTAINED = "ABSTAINED_BEFORE_TEST"
NOT_EVALUATED = "NOT_EVALUATED"

ALLOWED_STATUSES = {
    PASSED,
    REVIEW_REQUIRED,
    ABSTAINED,
}


def positive_integer(value: Any, name: str) -> int:
    """Validate a strictly positive integer."""

    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")

    return value


def nonnegative_integer(value: Any, name: str) -> int:
    """Validate a nonnegative integer."""

    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")

    return value


def finite_number(
    value: Any,
    name: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float | None:
    """Validate a nullable numeric statistic."""

    if value is None:
        return None

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")

    value = float(value)

    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")

    if minimum is not None and value < minimum:
        raise ValueError(f"{name} is below the minimum")

    if maximum is not None and value > maximum:
        raise ValueError(f"{name} is above the maximum")

    return value


def required_text(value: Any, name: str) -> str:
    """Validate a required identifier."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")

    return value


def file_sha256(path: str | Path) -> str:
    """Calculate a file checksum without loading the full file."""

    digest = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def normalize_horizons(horizons: list[int]) -> list[int]:
    """Normalize configured forecast horizons."""

    if not horizons:
        raise ValueError("At least one planned horizon is required")

    result = [positive_integer(value, "Forecast horizon") for value in horizons]

    if len(result) != len(set(result)):
        raise ValueError("Duplicate planned horizons")

    return sorted(result)


def load_verified_test_report(
    report_path: str | Path,
    expected_sha256: str,
) -> dict[str, Any]:
    """Load a frozen independent test report and verify its evidence."""

    path = Path(report_path)

    raw = path.read_bytes()

    actual_sha256 = hashlib.sha256(raw).hexdigest()

    if actual_sha256 != expected_sha256.lower():
        raise ValueError("Independent test report checksum mismatch")

    report = json.loads(raw.decode("utf-8-sig"))

    prediction_file = required_text(
        report.get("test_prediction_file"),
        "Test prediction filename",
    )

    if (
        Path(prediction_file).name != prediction_file
        or "/" in prediction_file
        or "\\" in prediction_file
        or prediction_file in {".", ".."}
    ):
        raise ValueError("Invalid test prediction filename")

    prediction_path = path.parent / prediction_file

    if not prediction_path.is_file():
        raise FileNotFoundError(prediction_path)

    if file_sha256(prediction_path) != report.get("test_prediction_sha256"):
        raise ValueError("Independent prediction checksum mismatch")

    return report


def validate_test_report(report: dict[str, Any]) -> None:
    """Reject incomplete or incompatible evaluation reports."""

    if report.get("test_version") != ("environmental-independent-test-1.0.0"):
        raise ValueError("Unsupported independent test version")

    if report.get("status") != "COMPLETED":
        raise ValueError("Independent evaluation is incomplete")

    if report.get("data_purpose") != "RESEARCH":
        raise ValueError("Only research reports are supported")

    if report.get("assessment_context") != "RETROSPECTIVE":
        raise ValueError("Expected retrospective assessment")

    if report.get("test_evaluated") is not True:
        raise ValueError("Independent test was not evaluated")

    if report.get("models_retrained") is not False:
        raise ValueError("Unexpected model retraining")

    if report.get("replacement_models_selected") is not False:
        raise ValueError("Unexpected replacement model selection")

    if report.get("production_approval") is not False:
        raise ValueError("Unexpected production approval")

    groups = report.get("groups")

    if not isinstance(groups, list) or not groups:
        raise ValueError("Independent test groups are required")

    if report.get("target_group_count") != len(groups):
        raise ValueError("Independent test group count mismatch")


def build_horizon_entry(
    group: dict[str, Any],
) -> dict[str, Any]:
    """Preserve an individual horizon's frozen evaluation evidence."""

    horizon = positive_integer(
        group["horizon_seconds"],
        "Forecast horizon",
    )

    status = group["test_status"]

    if status not in ALLOWED_STATUSES:
        raise ValueError("Unknown independent test status")

    if group.get("production_approval") is not False:
        raise ValueError("Unexpected group production approval")

    metrics = group["test_metrics"]

    total = nonnegative_integer(
        metrics["total_examples"],
        "Total test examples",
    )

    scored = nonnegative_integer(
        metrics["scored_examples"],
        "Scored test examples",
    )

    if scored > total:
        raise ValueError("Scored examples exceed total examples")

    coverage = finite_number(
        metrics["coverage"],
        "Test coverage",
        minimum=0.0,
        maximum=1.0,
    )

    expected_coverage = scored / total if total else 0.0

    if coverage is None or not math.isclose(
        coverage,
        expected_coverage,
        abs_tol=1e-9,
        rel_tol=1e-9,
    ):
        raise ValueError("Incorrect test coverage")

    mae = finite_number(
        metrics["mae"],
        "MAE",
        minimum=0.0,
    )

    rmse = finite_number(
        metrics["rmse"],
        "RMSE",
        minimum=0.0,
    )

    bias = finite_number(
        metrics["bias"],
        "Bias",
    )

    p90_error = finite_number(
        metrics.get("p90_absolute_error"),
        "Historical P90 absolute error",
        minimum=0.0,
    )

    if scored > 0 and any(value is None for value in (mae, rmse, bias)):
        raise ValueError("Scored group is missing error metrics")

    if status == PASSED:
        required_text(group.get("selected_model"), "Selected model")

        if scored == 0:
            raise ValueError("Passed group has no scored predictions")

    if status == ABSTAINED and scored != 0:
        raise ValueError("Abstained group contains predictions")

    comparison = group.get("matched_comparison") or {}

    improvement = finite_number(
        comparison.get("matched_improvement_percent"),
        "Matched improvement",
    )

    reasons = group.get("review_reasons") or []

    if not isinstance(reasons, list) or any(not isinstance(reason, str) for reason in reasons):
        raise ValueError("Invalid review reasons")

    return {
        "horizon_seconds": horizon,
        "horizon_hours": horizon / 3600,
        "test_status": status,
        "selected_strategy": group.get("selected_strategy"),
        "selected_model": group.get("selected_model"),
        "total_test_examples": total,
        "scored_test_examples": scored,
        "coverage": coverage,
        "mae": mae,
        "rmse": rmse,
        "bias": bias,
        "historical_p90_absolute_error": p90_error,
        "matched_improvement_percent": improvement,
        "review_reasons": reasons,
        "passed_research_screen": status == PASSED,
        "uncertainty_calibrated": False,
        "forecast_reliability_established": False,
        "production_approval": False,
    }


def missing_horizon_entry(horizon: int) -> dict[str, Any]:
    """Represent a planned horizon without evaluation evidence."""

    return {
        "horizon_seconds": horizon,
        "horizon_hours": horizon / 3600,
        "test_status": NOT_EVALUATED,
        "selected_strategy": None,
        "selected_model": None,
        "total_test_examples": 0,
        "scored_test_examples": 0,
        "coverage": None,
        "mae": None,
        "rmse": None,
        "bias": None,
        "historical_p90_absolute_error": None,
        "matched_improvement_percent": None,
        "review_reasons": ["NO_INDEPENDENT_EVALUATION"],
        "passed_research_screen": False,
        "uncertainty_calibrated": False,
        "forecast_reliability_established": False,
        "production_approval": False,
    }


def contiguous_prefix(
    planned_horizons: list[int],
    passed_horizons: list[int],
) -> list[int]:
    """Find the passed prefix of the ordered planned horizon grid."""

    passed = set(passed_horizons)

    result = []

    for horizon in planned_horizons:
        if horizon not in passed:
            break

        result.append(horizon)

    return result


def build_horizon_capability(
    report: dict[str, Any],
    *,
    planned_horizons: list[int],
    source_report_sha256: str,
) -> dict[str, Any]:
    """Build a research capability report from frozen test evidence."""

    validate_test_report(report)

    planned = normalize_horizons(planned_horizons)

    grouped = defaultdict(dict)
    identities = {}

    actual_status_counts = dict.fromkeys(ALLOWED_STATUSES, 0)

    total_examples = 0
    scored_examples = 0

    for group in report["groups"]:
        zone = required_text(group["zone_id"], "Zone ID")

        sensor = required_text(
            group["sensor_instance_id"],
            "Sensor ID",
        )

        family = required_text(group["family"], "Sensor family")

        unit = required_text(
            group["canonical_unit"],
            "Canonical unit",
        )

        key = (zone, sensor)
        identity = (family, unit)

        if key in identities and identities[key] != identity:
            raise ValueError("Conflicting sensor identity")

        identities[key] = identity

        entry = build_horizon_entry(group)

        horizon = entry["horizon_seconds"]

        if horizon not in planned:
            raise ValueError("Evaluated horizon is outside planned grid")

        if horizon in grouped[key]:
            raise ValueError("Duplicate sensor horizon")

        grouped[key][horizon] = entry

        actual_status_counts[entry["test_status"]] += 1

        total_examples += entry["total_test_examples"]
        scored_examples += entry["scored_test_examples"]

    expected_counts = {
        PASSED: report["groups_meeting_research_test_screen"],
        REVIEW_REQUIRED: report["review_required_groups"],
        ABSTAINED: report["abstained_groups"],
    }

    if actual_status_counts != expected_counts:
        raise ValueError("Independent test status count mismatch")

    if total_examples != report["total_test_targets"]:
        raise ValueError("Independent test target count mismatch")

    if scored_examples != report["scored_test_predictions"]:
        raise ValueError("Independent scored count mismatch")

    sensors = []

    for key in sorted(grouped):
        zone, sensor = key

        family, unit = identities[key]

        entries = [
            grouped[key].get(horizon) or missing_horizon_entry(horizon) for horizon in planned
        ]

        passed = [entry["horizon_seconds"] for entry in entries if entry["passed_research_screen"]]

        prefix = contiguous_prefix(planned, passed)

        review = [
            entry["horizon_seconds"] for entry in entries if entry["test_status"] == REVIEW_REQUIRED
        ]

        abstained = [
            entry["horizon_seconds"] for entry in entries if entry["test_status"] == ABSTAINED
        ]

        missing = [
            entry["horizon_seconds"] for entry in entries if entry["test_status"] == NOT_EVALUATED
        ]

        sensors.append(
            {
                "zone_id": zone,
                "sensor_instance_id": sensor,
                "family": family,
                "canonical_unit": unit,
                "planned_horizons_seconds": planned,
                "passed_horizons_seconds": passed,
                "review_required_horizons_seconds": review,
                "abstained_horizons_seconds": abstained,
                "unevaluated_horizons_seconds": missing,
                "contiguous_grid_prefix_seconds": prefix,
                "maximum_passed_horizon_seconds": (max(passed) if passed else None),
                "maximum_contiguous_grid_horizon_seconds": (max(prefix) if prefix else None),
                "has_gap_before_maximum": len(prefix) < len(passed),
                "uncertainty_calibrated": False,
                "forecast_reliability_established": False,
                "production_approval": False,
                "horizons": entries,
            }
        )

    common = set(planned)

    for sensor in sensors:
        common.intersection_update(sensor["passed_horizons_seconds"])

    common_horizons = sorted(common)

    common_prefix = contiguous_prefix(planned, common_horizons)

    return {
        "capability_version": CAPABILITY_VERSION,
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "source_test_report_sha256": source_report_sha256,
        "source_test_prediction_sha256": report["test_prediction_sha256"],
        "parent_dataset_sha256": report["parent_dataset_sha256"],
        "selection_report_sha256": report["selection_report_sha256"],
        "sensor_count": len(sensors),
        "planned_horizons_seconds": planned,
        "maximum_planned_horizon_seconds": max(planned),
        "evaluated_group_count": len(report["groups"]),
        "passed_group_count": actual_status_counts[PASSED],
        "review_required_group_count": actual_status_counts[REVIEW_REQUIRED],
        "abstained_group_count": actual_status_counts[ABSTAINED],
        "unevaluated_group_count": sum(
            len(sensor["unevaluated_horizons_seconds"]) for sensor in sensors
        ),
        "all_reported_sensors_common_passed_horizons_seconds": (common_horizons),
        "all_reported_sensors_common_grid_prefix_seconds": (common_prefix),
        "maximum_common_grid_horizon_seconds": (max(common_prefix) if common_prefix else None),
        "uncertainty_calibrated": False,
        "historical_errors_are_descriptive_only": True,
        "interpolation_authorized": False,
        "extrapolation_authorized": False,
        "replacement_models_selected": False,
        "forecasts_generated": False,
        "forecast_reliability_established": False,
        "landslide_prediction_validated": False,
        "production_approval": False,
        "sensors": sensors,
    }


def assess_requested_horizon(
    capability: dict[str, Any],
    *,
    zone_id: str,
    sensor_instance_id: str,
    horizon_seconds: int,
) -> dict[str, Any]:
    """Assess one exact requested horizon without interpolation."""

    positive_integer(horizon_seconds, "Requested horizon")

    result = {
        "zone_id": zone_id,
        "sensor_instance_id": sensor_instance_id,
        "requested_horizon_seconds": horizon_seconds,
        "status": "UNKNOWN_SENSOR",
        "selected_model": None,
        "passed_research_screen": False,
        "forecast_generated": False,
        "operational_forecast_authorized": False,
        "production_approval": False,
    }

    for sensor in capability["sensors"]:
        if sensor["zone_id"] != zone_id or sensor["sensor_instance_id"] != sensor_instance_id:
            continue

        result["status"] = "UNTESTED_HORIZON"

        for entry in sensor["horizons"]:
            if entry["horizon_seconds"] != horizon_seconds:
                continue

            result["status"] = entry["test_status"]

            result["passed_research_screen"] = entry["passed_research_screen"]

            result["selected_model"] = entry["selected_model"]

            return result

        return result

    return result


def assess_requested_date(
    capability: dict[str, Any],
    *,
    zone_id: str,
    sensor_instance_id: str,
    forecast_origin: datetime,
    target_at: datetime,
) -> dict[str, Any]:
    """Translate a requested future date into an exact horizon."""

    for value in (forecast_origin, target_at):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timezone-aware timestamps are required")

    origin = forecast_origin.astimezone(UTC)
    target = target_at.astimezone(UTC)

    duration = target - origin

    if duration <= timedelta(0):
        raise ValueError("Target must be after forecast origin")

    if duration.microseconds:
        raise ValueError("Subsecond horizon is not supported")

    horizon = duration.days * 86400 + duration.seconds

    result = assess_requested_horizon(
        capability,
        zone_id=zone_id,
        sensor_instance_id=sensor_instance_id,
        horizon_seconds=horizon,
    )

    result["forecast_origin"] = origin.isoformat()
    result["target_at"] = target.isoformat()

    return result


def main() -> None:
    """Generate the dynamic research horizon capability report."""

    parser = argparse.ArgumentParser(
        description=("Assess research forecasting horizons using frozen independent test evidence")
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
        "--planned-horizons",
        nargs="+",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    report = load_verified_test_report(
        args.test_report,
        args.test_report_sha256,
    )

    capability = build_horizon_capability(
        report,
        planned_horizons=args.planned_horizons,
        source_report_sha256=args.test_report_sha256.lower(),
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    # Never silently overwrite an existing research artifact.
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            capability,
            stream,
            indent=4,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {key: value for key, value in capability.items() if key != "sensors"}

    print(json.dumps(summary, indent=4))

    print(f"Capability report: {args.output}")


if __name__ == "__main__":
    main()
