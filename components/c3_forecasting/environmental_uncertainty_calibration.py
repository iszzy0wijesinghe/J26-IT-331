"""Research uncertainty calibration for GeoNex C3 forecasts."""

import argparse
import gzip
import json
import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from components.c3_forecasting.environmental_horizon_capability import (
    PASSED,
    file_sha256,
    load_verified_test_report,
)

CALIBRATION_VERSION = "environmental-uncertainty-1.0.0"

DEFAULT_REQUESTED_COVERAGE = 0.90
DEFAULT_MINIMUM_EXAMPLES = 30


def parse_datetime(value: str | datetime) -> datetime:
    """Normalize a timezone-aware timestamp to UTC."""

    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if not isinstance(value, datetime):
        raise ValueError("Invalid timestamp")

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")

    return value.astimezone(UTC)


def finite_value(value: Any, name: str) -> float:
    """Reject invalid numeric evidence."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be numeric")

    result = float(value)

    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")

    return result


def positive_integer(value: Any, name: str) -> int:
    """Validate a positive integer."""

    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")

    return value


def required_identifier(value: Any, name: str) -> str:
    """Validate an evidence identifier."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")

    return value


def validate_requested_coverage(value: float) -> float:
    """Validate the requested nominal interval coverage."""

    coverage = finite_value(
        value,
        "Requested coverage",
    )

    if not 0.0 < coverage < 1.0:
        raise ValueError("Requested coverage must be between zero and one")

    return coverage


def read_jsonl(path: str | Path):
    """Read a plain or compressed JSON Lines evidence file."""

    path = Path(path)

    opener = gzip.open if path.suffix == ".gz" else open

    with opener(path, "rt", encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def determine_test_boundary(
    prediction_records,
    *,
    expected_count: int,
) -> datetime:
    """Find the latest timestamp used by independent test evidence.

    Only timestamp metadata is used. Test errors are not used
    to estimate prediction intervals.
    """

    positive_integer(
        expected_count,
        "Expected test prediction count",
    )

    latest = None
    count = 0

    for record in prediction_records:
        if record.get("partition") != "TEST":
            raise ValueError("Expected independent TEST evidence")

        origin = parse_datetime(record["forecast_origin"])

        target = parse_datetime(record["target_at"])

        available = parse_datetime(record["actual_available_at"])

        if target <= origin:
            raise ValueError("Invalid test target timestamp")

        latest_record_timestamp = max(
            origin,
            target,
            available,
        )

        if latest is None or latest_record_timestamp > latest:
            latest = latest_record_timestamp

        count += 1

    if count != expected_count:
        raise ValueError("Independent test prediction count mismatch")

    if latest is None:
        raise ValueError("No independent test evidence")

    return latest


def load_calibration_context(
    *,
    capability_path: str | Path,
    capability_sha256: str,
    test_report_path: str | Path,
    test_report_sha256: str,
) -> tuple[dict[str, Any], datetime]:
    """Verify the capability report and calibration boundary."""

    capability_path = Path(capability_path)

    if file_sha256(capability_path) != (capability_sha256.lower()):
        raise ValueError("Capability report checksum mismatch")

    capability = json.loads(capability_path.read_text(encoding="utf-8-sig"))

    if capability.get("capability_version") != ("environmental-horizon-capability-1.0.0"):
        raise ValueError("Unsupported capability version")

    if capability.get("data_purpose") != "RESEARCH":
        raise ValueError("Only research capability supported")

    if capability.get("production_approval") is not False:
        raise ValueError("Unexpected production approval")

    if capability.get("source_test_report_sha256") != (test_report_sha256.lower()):
        raise ValueError("Capability test report identity mismatch")

    report = load_verified_test_report(
        test_report_path,
        test_report_sha256,
    )

    if capability.get("source_test_prediction_sha256") != (report["test_prediction_sha256"]):
        raise ValueError("Test prediction identity mismatch")

    if capability.get("selection_report_sha256") != (report["selection_report_sha256"]):
        raise ValueError("Frozen selection identity mismatch")

    if capability.get("parent_dataset_sha256") != (report["parent_dataset_sha256"]):
        raise ValueError("Research dataset identity mismatch")

    prediction_path = Path(test_report_path).parent / report["test_prediction_file"]

    boundary = determine_test_boundary(
        read_jsonl(prediction_path),
        expected_count=report["total_test_targets"],
    )

    return capability, boundary


def build_group_index(
    capability: dict[str, Any],
) -> dict[tuple[str, str, int], dict[str, Any]]:
    """Index every sensor and forecast horizon separately."""

    index = {}

    for sensor in capability["sensors"]:
        zone = required_identifier(
            sensor["zone_id"],
            "Zone ID",
        )

        sensor_id = required_identifier(
            sensor["sensor_instance_id"],
            "Sensor ID",
        )

        for horizon in sensor["horizons"]:
            seconds = positive_integer(
                horizon["horizon_seconds"],
                "Forecast horizon",
            )

            key = (zone, sensor_id, seconds)

            if key in index:
                raise ValueError("Duplicate capability group")

            index[key] = {
                "zone_id": zone,
                "sensor_instance_id": sensor_id,
                "family": sensor["family"],
                "canonical_unit": sensor["canonical_unit"],
                "horizon_seconds": seconds,
                "selected_model": horizon["selected_model"],
                "selected_strategy": horizon["selected_strategy"],
                "test_status": horizon["test_status"],
            }

    return index


def absolute_forecast_error(
    actual_value: float,
    predicted_value: float,
) -> float:
    """Calculate the absolute error in the sensor's canonical unit."""

    actual = finite_value(
        actual_value,
        "Actual value",
    )

    predicted = finite_value(
        predicted_value,
        "Predicted value",
    )

    return finite_value(
        abs(actual - predicted),
        "Absolute forecasting error",
    )


def estimate_interval_radius(
    errors: list[float],
    *,
    requested_coverage: float,
    minimum_examples: int,
) -> float | None:
    """Estimate a symmetric research interval radius.

    Uses the finite-sample conformal-style order statistic.

    Temporal dependence and distribution shift mean that
    nominal coverage must not be treated as guaranteed.
    """

    coverage = validate_requested_coverage(requested_coverage)

    minimum = positive_integer(
        minimum_examples,
        "Minimum calibration examples",
    )

    if len(errors) < minimum:
        return None

    cleaned = []

    for error in errors:
        value = finite_value(
            error,
            "Calibration error",
        )

        if value < 0:
            raise ValueError("Calibration error cannot be negative")

        cleaned.append(value)

    ordered = sorted(cleaned)

    sample_count = len(ordered)

    rank = math.ceil((sample_count + 1) * coverage)

    if rank > sample_count:
        return None

    return ordered[rank - 1]


def validate_calibration_record(
    record: dict[str, Any],
    *,
    group: dict[str, Any],
    selection_sha256: str,
    test_boundary: datetime,
    as_of: datetime,
) -> dict[str, Any]:
    """Validate a separately reconciled calibration record."""

    if record.get("partition") != "CALIBRATION":
        raise ValueError("Only separate CALIBRATION records are accepted")

    if record.get("data_purpose") != "RESEARCH":
        raise ValueError("Only research evidence is accepted")

    if record.get("selection_report_sha256") != (selection_sha256):
        raise ValueError("Calibration selection identity mismatch")

    if group["test_status"] != PASSED:
        raise ValueError("Forecast group has not passed the research screen")

    if record.get("selected_model") != group["selected_model"]:
        raise ValueError("Calibration model mismatch")

    if record.get("selected_strategy") != group["selected_strategy"]:
        raise ValueError("Calibration strategy mismatch")

    if record.get("family") != group["family"]:
        raise ValueError("Calibration sensor family mismatch")

    if record.get("canonical_unit") != group["canonical_unit"]:
        raise ValueError("Calibration unit mismatch")

    if record.get("actual_verified") is not True:
        raise ValueError("Actual observation is not verified")

    if record.get("actual_is_estimated") is not False:
        raise ValueError("Estimated actual value is not accepted")

    forecast_id = required_identifier(
        record.get("forecast_id"),
        "Forecast ID",
    )

    actual_id = required_identifier(
        record.get("actual_observation_id"),
        "Actual observation ID",
    )

    origin = parse_datetime(record["forecast_origin"])

    issued_at = parse_datetime(record["forecast_issued_at"])

    target = parse_datetime(record["target_at"])

    observed = parse_datetime(record["actual_observed_at"])

    available = parse_datetime(record["actual_available_at"])

    if origin <= test_boundary:
        raise ValueError("Calibration origin overlaps previous test evidence")

    expected_target = origin + timedelta(seconds=group["horizon_seconds"])

    if target != expected_target:
        raise ValueError("Calibration horizon mismatch")

    if not origin <= issued_at < target:
        raise ValueError("Invalid forecast issuance timestamp")

    # Version 1 deliberately requires exact target alignment.
    if observed != target:
        raise ValueError("Actual observation is not target-aligned")

    if available < observed:
        raise ValueError("Invalid actual availability timestamp")

    if available > as_of:
        raise ValueError("Future actual evidence is not available")

    actual = finite_value(
        record["actual_value"],
        "Actual value",
    )

    predicted = finite_value(
        record["predicted_value"],
        "Predicted value",
    )

    return {
        "forecast_id": forecast_id,
        "actual_observation_id": actual_id,
        "forecast_origin": origin,
        "actual_available_at": available,
        "absolute_error": absolute_forecast_error(
            actual,
            predicted,
        ),
    }


def build_uncertainty_report(
    capability: dict[str, Any],
    calibration_records,
    *,
    test_boundary: str | datetime,
    as_of: str | datetime,
    requested_coverage: float = DEFAULT_REQUESTED_COVERAGE,
    minimum_examples: int = DEFAULT_MINIMUM_EXAMPLES,
) -> dict[str, Any]:
    """Estimate intervals using separate post-test evidence."""

    boundary = parse_datetime(test_boundary)
    evaluation_time = parse_datetime(as_of)

    coverage = validate_requested_coverage(requested_coverage)

    minimum = positive_integer(
        minimum_examples,
        "Minimum calibration examples",
    )

    if evaluation_time < boundary:
        raise ValueError("As-of timestamp precedes test boundary")

    selection_sha256 = required_identifier(
        capability.get("selection_report_sha256"),
        "Frozen selection checksum",
    )

    index = build_group_index(capability)

    grouped_errors = defaultdict(list)
    seen_forecast_ids = set()
    seen_origins = set()
    seen_actuals = set()

    total_records = 0

    for record in calibration_records:
        key = (
            record["zone_id"],
            record["sensor_instance_id"],
            positive_integer(
                record["horizon_seconds"],
                "Forecast horizon",
            ),
        )

        if key not in index:
            raise ValueError("Unknown calibration group")

        validated = validate_calibration_record(
            record,
            group=index[key],
            selection_sha256=selection_sha256,
            test_boundary=boundary,
            as_of=evaluation_time,
        )

        forecast_id = validated["forecast_id"]

        origin_key = (
            key,
            validated["forecast_origin"],
        )

        actual_key = (
            key,
            validated["actual_observation_id"],
        )

        if forecast_id in seen_forecast_ids:
            raise ValueError("Duplicate calibration forecast")

        if origin_key in seen_origins:
            raise ValueError("Duplicate calibration origin")

        if actual_key in seen_actuals:
            raise ValueError("Repeated actual calibration target")

        seen_forecast_ids.add(forecast_id)
        seen_origins.add(origin_key)
        seen_actuals.add(actual_key)

        grouped_errors[key].append(validated["absolute_error"])

        total_records += 1

    groups = []

    for key in sorted(index):
        group = index[key]

        errors = grouped_errors.get(key, [])

        radius = None

        if group["test_status"] != PASSED:
            status = "BLOCKED_BY_RESEARCH_SCREEN"

        elif not errors:
            status = "NO_CALIBRATION_DATA"

        elif len(errors) < minimum:
            status = "INSUFFICIENT_CALIBRATION_DATA"

        else:
            radius = estimate_interval_radius(
                errors,
                requested_coverage=coverage,
                minimum_examples=minimum,
            )

            if radius is None:
                status = "INSUFFICIENT_QUANTILE_SUPPORT"
            else:
                status = "RADIUS_ESTIMATED_AWAITING_VERIFICATION"

        mean_error = sum(errors) / len(errors) if errors else None

        groups.append(
            {
                **group,
                "calibration_status": status,
                "calibration_examples": len(errors),
                "requested_coverage": coverage,
                "calibration_mae": mean_error,
                "interval_radius": radius,
                "interval_radius_unit": group["canonical_unit"],
                "interval_available": radius is not None,
                "independent_interval_coverage": None,
                "coverage_verified": False,
                "forecast_reliability_established": False,
                "production_approval": False,
            }
        )

    return {
        "calibration_version": CALIBRATION_VERSION,
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE_OR_PROSPECTIVE",
        "selection_report_sha256": selection_sha256,
        "source_test_report_sha256": capability.get("source_test_report_sha256"),
        "as_of": evaluation_time.isoformat(),
        "earliest_origin_exclusive": boundary.isoformat(),
        "requested_coverage": coverage,
        "minimum_calibration_examples": minimum,
        "total_groups": len(groups),
        "total_calibration_examples": total_records,
        "estimated_radius_groups": sum(group["interval_available"] for group in groups),
        "no_calibration_data_groups": sum(
            group["calibration_status"] == "NO_CALIBRATION_DATA" for group in groups
        ),
        "insufficient_calibration_data_groups": sum(
            group["calibration_status"] == "INSUFFICIENT_CALIBRATION_DATA" for group in groups
        ),
        "insufficient_quantile_support_groups": sum(
            group["calibration_status"] == "INSUFFICIENT_QUANTILE_SUPPORT" for group in groups
        ),
        "blocked_groups": sum(
            group["calibration_status"] == "BLOCKED_BY_RESEARCH_SCREEN" for group in groups
        ),
        "method": "ABSOLUTE_RESIDUAL_ORDER_STATISTIC",
        "validation_errors_used_for_calibration": False,
        "independent_test_errors_used_for_calibration": False,
        "minimum_samples_do_not_establish_independence": True,
        "calibration_source_authenticity_independently_verified": (False),
        "nominal_coverage_guaranteed": False,
        "uncertainty_calibrated": False,
        "independent_interval_evaluation_completed": False,
        "landslide_prediction_validated": False,
        "production_approval": False,
        "groups": groups,
    }


def build_prediction_interval(
    predicted_value: float,
    calibration_group: dict[str, Any],
) -> dict[str, Any]:
    """Attach an exploratory interval without clipping predictions."""

    prediction = finite_value(
        predicted_value,
        "Predicted value",
    )

    radius = calibration_group.get("interval_radius")

    result = {
        "predicted_value": prediction,
        "lower_bound": None,
        "upper_bound": None,
        "interval_available": False,
        "interval_status": "UNAVAILABLE",
        "requested_coverage": calibration_group.get("requested_coverage"),
        "coverage_verified": False,
        "production_approval": False,
    }

    if calibration_group.get("interval_available") is not True or radius is None:
        return result

    radius = finite_value(
        radius,
        "Interval radius",
    )

    if radius < 0:
        raise ValueError("Interval radius cannot be negative")

    result.update(
        {
            "lower_bound": finite_value(
                prediction - radius,
                "Lower bound",
            ),
            "upper_bound": finite_value(
                prediction + radius,
                "Upper bound",
            ),
            "interval_available": True,
            "interval_status": "EXPLORATORY_UNVERIFIED",
        }
    )

    return result


def main() -> None:
    """Generate a calibration-readiness or uncertainty report."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 research uncertainty calibration"))

    parser.add_argument(
        "--capability-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--capability-sha256",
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
        "--calibration-records",
        type=Path,
    )

    parser.add_argument(
        "--calibration-records-sha256",
    )

    parser.add_argument(
        "--as-of",
        required=True,
    )

    parser.add_argument(
        "--requested-coverage",
        type=float,
        default=DEFAULT_REQUESTED_COVERAGE,
    )

    parser.add_argument(
        "--minimum-examples",
        type=int,
        default=DEFAULT_MINIMUM_EXAMPLES,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    capability, boundary = load_calibration_context(
        capability_path=args.capability_report,
        capability_sha256=args.capability_sha256,
        test_report_path=args.test_report,
        test_report_sha256=args.test_report_sha256,
    )

    records = []
    calibration_hash = None

    if args.calibration_records is not None:
        calibration_hash = file_sha256(args.calibration_records)

        if (
            args.calibration_records_sha256 is None
            or calibration_hash != args.calibration_records_sha256.lower()
        ):
            raise ValueError("Calibration records checksum mismatch")

        records = read_jsonl(args.calibration_records)

    elif args.calibration_records_sha256 is not None:
        raise ValueError("Calibration records file is required")

    report = build_uncertainty_report(
        capability,
        records,
        test_boundary=boundary,
        as_of=args.as_of,
        requested_coverage=args.requested_coverage,
        minimum_examples=args.minimum_examples,
    )

    report["source_capability_sha256"] = args.capability_sha256.lower()

    report["source_calibration_records_sha256"] = calibration_hash

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            report,
            stream,
            indent=4,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {key: value for key, value in report.items() if key != "groups"}

    print(json.dumps(summary, indent=4))

    print(f"Uncertainty report: {args.output}")


if __name__ == "__main__":
    main()
