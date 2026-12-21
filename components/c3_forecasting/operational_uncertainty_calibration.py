"""Development prediction interval calibration for GeoNex C3."""

import argparse
import json
from collections import Counter, defaultdict
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

from components.c3_forecasting.operational_forecast_ledger import (
    review_reconciliation,
    verify_document,
)
from components.c3_forecasting.operational_forecast_timeline import (
    build_operational_forecast_timeline,
    parse_timestamp,
    require_finite_number,
    require_positive_integer,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

UNCERTAINTY_VERSION = "operational-uncertainty-calibration-1.0.0"

DEFAULT_NOMINAL_COVERAGE = 0.90

DEFAULT_MINIMUM_SAMPLES = 30

CALIBRATED = "LOCAL_DEVELOPMENT_INTERVAL_AVAILABLE"

INSUFFICIENT = "INSUFFICIENT_CALIBRATION_EVIDENCE"


def validate_coverage(value: float) -> float:
    """Validate a nominal prediction interval coverage."""

    coverage = require_finite_number(
        value,
        "Nominal coverage",
    )

    if not 0.0 < coverage < 1.0:
        raise ValueError("Nominal coverage must be between zero and one")

    return coverage


def calibration_group_key(row: dict) -> tuple:
    """Keep calibration independent across forecast contracts."""

    return (
        row["source_origin"],
        row["zone_id"],
        row["sensor_instance_id"],
        row["family"],
        row["canonical_unit"],
        row["calibration_version"],
        row["model_id"],
        row["model_artifact_sha256"],
        row["model_contract_sha256"],
        row["horizon_seconds"],
    )


def group_identity(key: tuple) -> dict:
    """Serialize the calibration group identity."""

    return {
        "source_origin": key[0],
        "zone_id": key[1],
        "sensor_instance_id": key[2],
        "family": key[3],
        "canonical_unit": key[4],
        "calibration_version": key[5],
        "model_id": key[6],
        "model_artifact_sha256": key[7],
        "model_contract_sha256": key[8],
        "horizon_seconds": key[9],
    }


def residual_quantile(
    residuals: list[float],
    *,
    nominal_coverage: float,
    minimum_samples: int,
) -> dict:
    """Calculate the finite-sample absolute residual quantile."""

    coverage = validate_coverage(nominal_coverage)

    require_positive_integer(
        minimum_samples,
        "Minimum calibration samples",
    )

    scores = sorted(
        require_finite_number(
            residual,
            "Calibration residual",
        )
        for residual in residuals
    )

    if any(score < 0 for score in scores):
        raise ValueError("Absolute residual cannot be negative")

    count = len(scores)

    rank = int(
        (Decimal(count + 1) * Decimal(str(coverage))).to_integral_value(rounding=ROUND_CEILING)
    )

    if count < minimum_samples or rank > count:
        return {
            "status": INSUFFICIENT,
            "sample_count": count,
            "quantile_rank": rank,
            "interval_radius": None,
            "nominal_coverage": coverage,
        }

    return {
        "status": CALIBRATED,
        "sample_count": count,
        "quantile_rank": rank,
        "interval_radius": scores[rank - 1],
        "nominal_coverage": coverage,
    }


def collect_calibration_evidence(
    *,
    reconciliation_reports: list[dict],
    ledger_path: str | Path,
    source_origin: str,
    cutoff,
) -> tuple[list[dict], dict]:
    """Collect locally verified prospective calibration evidence."""

    by_prediction = defaultdict(list)

    statistics = Counter()

    for report in reconciliation_reports:
        verify_document(
            report,
            "reconciliation_sha256",
        )

        if report["reconciliation_version"] != "operational-forecast-reconciliation-1.0.0":
            raise ValueError("Unsupported reconciliation version")

        statistics["input_reconciliation_report_count"] += 1

        if report["source_origin"] != source_origin:
            statistics["excluded_source_report_count"] += 1

            continue

        if parse_timestamp(report["reconciled_as_of"]) > cutoff:
            statistics["excluded_late_report_count"] += 1

            continue

        review = review_reconciliation(
            reconciliation_report=report,
            ledger_path=ledger_path,
        )

        statistics["reviewed_reconciliation_report_count"] += 1

        for decision in review["rows"]:
            if decision.get("eligible_for_development_calibration") is not True:
                statistics["ineligible_review_row_count"] += 1

                continue

            row = decision["reconciliation_row"]

            if row["source_origin"] != source_origin:
                statistics["excluded_source_row_count"] += 1

                continue

            if (
                max(
                    parse_timestamp(row["actual_observed_at"]),
                    parse_timestamp(row["actual_available_at"]),
                    parse_timestamp(row["actual_stored_at"]),
                )
                > cutoff
            ):
                statistics["excluded_future_actual_count"] += 1

                continue

            sample = {
                **group_identity(calibration_group_key(row)),
                "prediction_id": row["prediction_id"],
                "actual_observation_id": (row["actual_observation_id"]),
                "actual_event_id": row["actual_event_id"],
                "forecast_origin": row["forecast_origin"],
                "target_at": row["target_at"],
                "issued_at": decision["issued_at"],
                "receipt_sha256": decision["receipt_sha256"],
                "predicted_value": row["predicted_value"],
                "actual_value": row["actual_value"],
                "absolute_error": row["absolute_error"],
            }

            by_prediction[sample["prediction_id"]].append(sample)

    unique = []

    for candidates in by_prediction.values():
        first = candidates[0]

        if any(candidate != first for candidate in candidates[1:]):
            statistics["conflicting_prediction_count"] += 1

            continue

        unique.append(first)

        statistics["duplicate_prediction_count"] += len(candidates) - 1

    grouped_targets = defaultdict(list)

    for sample in unique:
        key = (
            *calibration_group_key(sample),
            parse_timestamp(sample["target_at"]),
        )

        grouped_targets[key].append(sample)

    selected = []

    for candidates in grouped_targets.values():
        actual_identities = {
            (
                candidate["actual_observation_id"],
                candidate["actual_event_id"],
                candidate["actual_value"],
            )
            for candidate in candidates
        }

        if len(actual_identities) != 1:
            statistics["conflicting_target_count"] += 1

            continue

        # Use the earliest issued prediction when several
        # forecasts refer to the same model and actual target.

        first_issued = min(
            candidates,
            key=lambda candidate: (
                parse_timestamp(candidate["issued_at"]),
                candidate["prediction_id"],
            ),
        )

        selected.append(first_issued)

        statistics["duplicate_target_count"] += len(candidates) - 1

    observation_targets = defaultdict(set)

    for sample in selected:
        key = (
            *calibration_group_key(sample),
            sample["actual_observation_id"],
        )

        observation_targets[key].add(parse_timestamp(sample["target_at"]))

    final_samples = []

    for sample in selected:
        key = (
            *calibration_group_key(sample),
            sample["actual_observation_id"],
        )

        if len(observation_targets[key]) != 1:
            statistics["reused_actual_identity_count"] += 1

            continue

        final_samples.append(sample)

    final_samples.sort(
        key=lambda sample: (
            calibration_group_key(sample),
            parse_timestamp(sample["target_at"]),
            sample["prediction_id"],
        )
    )

    statistics["eligible_unique_sample_count"] = len(final_samples)

    return final_samples, dict(sorted(statistics.items()))


def build_calibration_groups(
    *,
    samples: list[dict],
    nominal_coverage: float,
    minimum_samples: int,
) -> dict:
    """Build independent residual calibration groups."""

    grouped = defaultdict(list)

    for sample in samples:
        grouped[calibration_group_key(sample)].append(sample)

    result = {}

    for key in sorted(grouped):
        group = grouped[key]

        quantile = residual_quantile(
            [sample["absolute_error"] for sample in group],
            nominal_coverage=nominal_coverage,
            minimum_samples=minimum_samples,
        )

        target_times = sorted(parse_timestamp(sample["target_at"]) for sample in group)

        calibration = {
            **group_identity(key),
            **quantile,
            "minimum_samples": minimum_samples,
            "earliest_calibration_target_at": (target_times[0].isoformat()),
            "latest_calibration_target_at": (target_times[-1].isoformat()),
            "sample_prediction_ids": sorted(sample["prediction_id"] for sample in group),
            "prospective_validation_completed": False,
            "empirical_future_coverage_verified": False,
            "externally_trusted_timestamp": False,
            "production_approval": False,
        }

        calibration["calibration_group_sha256"] = canonical_sha256(calibration)

        result[key] = calibration

    return result


def build_prediction_interval(
    *,
    prediction: dict,
    calibration: dict | None,
    nominal_coverage: float,
    minimum_samples: int,
) -> dict:
    """Attach a separate development interval to a forecast."""

    predicted_value = require_finite_number(
        prediction["predicted_value"],
        "Predicted value",
    )

    result = {
        **group_identity(calibration_group_key(prediction)),
        "prediction_id": prediction["prediction_id"],
        "forecast_origin": prediction["forecast_origin"],
        "target_at": prediction["target_at"],
        "predicted_value": predicted_value,
        "status": INSUFFICIENT,
        "lower_bound": None,
        "upper_bound": None,
        "interval_radius": None,
        "nominal_coverage": nominal_coverage,
        "minimum_samples": minimum_samples,
        "calibration_sample_count": 0,
        "calibration_group_sha256": None,
        "interval_calibrated": False,
        "empirical_future_coverage_verified": False,
        "physical_bounds_clipping_performed": False,
        "landslide_probability_calculated": False,
        "production_approval": False,
    }

    if calibration is None:
        return result

    result["calibration_sample_count"] = calibration["sample_count"]

    result["calibration_group_sha256"] = calibration["calibration_group_sha256"]

    if calibration["status"] != CALIBRATED:
        return result

    radius = require_finite_number(
        calibration["interval_radius"],
        "Prediction interval radius",
    )

    lower = require_finite_number(
        predicted_value - radius,
        "Lower prediction bound",
    )

    upper = require_finite_number(
        predicted_value + radius,
        "Upper prediction bound",
    )

    result.update(
        {
            "status": CALIBRATED,
            "lower_bound": lower,
            "upper_bound": upper,
            "interval_radius": radius,
            "interval_calibrated": True,
        }
    )

    return result


def build_operational_uncertainty_report(
    *,
    inference_report: dict,
    reconciliation_reports: list[dict],
    ledger_path: str | Path,
    nominal_coverage: float = DEFAULT_NOMINAL_COVERAGE,
    minimum_samples: int = DEFAULT_MINIMUM_SAMPLES,
) -> dict:
    """Calibrate development prediction intervals without look-ahead."""

    build_operational_forecast_timeline(inference_report)

    coverage = validate_coverage(nominal_coverage)

    require_positive_integer(
        minimum_samples,
        "Minimum calibration samples",
    )

    cutoff = parse_timestamp(inference_report["forecast_origin"])

    samples, statistics = collect_calibration_evidence(
        reconciliation_reports=reconciliation_reports,
        ledger_path=ledger_path,
        source_origin=inference_report["source_origin"],
        cutoff=cutoff,
    )

    calibrations = build_calibration_groups(
        samples=samples,
        nominal_coverage=coverage,
        minimum_samples=minimum_samples,
    )

    intervals = [
        build_prediction_interval(
            prediction=prediction,
            calibration=calibrations.get(calibration_group_key(prediction)),
            nominal_coverage=coverage,
            minimum_samples=minimum_samples,
        )
        for prediction in sorted(
            inference_report["predictions"],
            key=lambda item: (
                item["target_at"],
                item["zone_id"],
                item["sensor_instance_id"],
                item["model_id"],
            ),
        )
    ]

    calibrated_count = sum(interval["interval_calibrated"] for interval in intervals)

    if not intervals:
        status = "NO_FORECASTS_FOR_UNCERTAINTY"

    elif not calibrated_count:
        status = "NO_CALIBRATED_INTERVALS"

    elif calibrated_count != len(intervals):
        status = "PARTIAL_UNCERTAINTY_CALIBRATION"

    else:
        status = "DEVELOPMENT_INTERVALS_AVAILABLE"

    report = {
        "uncertainty_version": UNCERTAINTY_VERSION,
        "status": status,
        "source_origin": inference_report["source_origin"],
        "forecast_origin": inference_report["forecast_origin"],
        "calibration_cutoff": cutoff.isoformat(),
        "snapshot_sha256": inference_report["snapshot_sha256"],
        "parent_inference_report_sha256": (inference_report["inference_report_sha256"]),
        "method": "FINITE_SAMPLE_ABSOLUTE_RESIDUAL_QUANTILE",
        "nominal_coverage": coverage,
        "minimum_samples": minimum_samples,
        "input_reconciliation_report_count": (len(reconciliation_reports)),
        "eligible_unique_sample_count": len(samples),
        "calibration_group_count": len(calibrations),
        "calibrated_group_count": sum(
            item["status"] == CALIBRATED for item in calibrations.values()
        ),
        "input_prediction_count": len(intervals),
        "calibrated_prediction_count": calibrated_count,
        "uncalibrated_prediction_count": (len(intervals) - calibrated_count),
        "evidence_statistics": statistics,
        "calibration_groups": [calibrations[key] for key in sorted(calibrations)],
        "prediction_intervals": intervals,
        "uncertainty_calibration_performed": (calibrated_count > 0),
        "independent_test_used_for_calibration": False,
        "empirical_future_coverage_verified": False,
        "externally_trusted_timestamp": False,
        "horizon_extrapolation_performed": False,
        "original_predictions_modified": False,
        "landslide_probability_calculated": False,
        "automatic_learning_performed": False,
        "models_retrained": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["uncertainty_report_sha256"] = canonical_sha256(report)

    return report


def load_json(path: Path) -> dict:
    """Read a JSON development artifact."""

    return json.loads(path.read_text(encoding="utf-8-sig"))


def main() -> None:
    """Run local development uncertainty calibration."""

    parser = argparse.ArgumentParser(description="GeoNex C3 prediction interval calibration")

    parser.add_argument(
        "--inference-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--reconciliation-reports",
        type=Path,
        nargs="*",
        default=[],
    )

    parser.add_argument(
        "--ledger",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--nominal-coverage",
        type=float,
        default=DEFAULT_NOMINAL_COVERAGE,
    )

    parser.add_argument(
        "--minimum-samples",
        type=int,
        default=DEFAULT_MINIMUM_SAMPLES,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    report = build_operational_uncertainty_report(
        inference_report=load_json(args.inference_report),
        reconciliation_reports=[load_json(path) for path in args.reconciliation_reports],
        ledger_path=args.ledger,
        nominal_coverage=args.nominal_coverage,
        minimum_samples=args.minimum_samples,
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

    summary = {
        key: value
        for key, value in report.items()
        if key
        not in (
            "calibration_groups",
            "prediction_intervals",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Operational uncertainty report: {args.output}")


if __name__ == "__main__":
    main()
