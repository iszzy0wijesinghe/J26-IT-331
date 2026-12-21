"""Development performance and drift monitoring for GeoNex C3."""

import argparse
import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from components.c3_forecasting import (
    operational_forecast_ledger as ledger,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
    require_finite_number,
    require_positive_integer,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.operational_uncertainty_calibration import (
    calibration_group_key,
    collect_calibration_evidence,
    group_identity,
)

MONITOR_VERSION = "operational-performance-monitor-1.0.0"

DEFAULT_REFERENCE_WINDOW_SIZE = 60

DEFAULT_RECENT_WINDOW_SIZE = 30

DEFAULT_MINIMUM_SAMPLES = 20

DEFAULT_MINIMUM_COVERAGE = 0.90

DEFAULT_DRIFT_MAE_RATIO = 1.25

INSUFFICIENT = "INSUFFICIENT_MONITORING_EVIDENCE"

STABLE = "STABLE_UNDER_DEVELOPMENT_POLICY"

DRIFT = "POTENTIAL_ERROR_DRIFT_REVIEW_REQUIRED"

ZERO_REFERENCE = "ZERO_REFERENCE_MAE_REVIEW_REQUIRED"


def validate_monitoring_policy(
    *,
    reference_window_size: int,
    recent_window_size: int,
    minimum_samples: int,
    minimum_coverage: float,
    drift_mae_ratio: float,
) -> None:
    """Validate the configurable development monitoring policy."""

    require_positive_integer(
        reference_window_size,
        "Reference window size",
    )

    require_positive_integer(
        recent_window_size,
        "Recent window size",
    )

    require_positive_integer(
        minimum_samples,
        "Minimum monitoring samples",
    )

    if minimum_samples > min(
        reference_window_size,
        recent_window_size,
    ):
        raise ValueError("Minimum samples exceed monitoring window size")

    minimum_coverage = require_finite_number(
        minimum_coverage,
        "Minimum monitoring coverage",
    )

    if not 0.0 < minimum_coverage <= 1.0:
        raise ValueError("Invalid minimum monitoring coverage")

    drift_mae_ratio = require_finite_number(
        drift_mae_ratio,
        "Drift MAE ratio",
    )

    if drift_mae_ratio <= 1.0:
        raise ValueError("Drift MAE ratio must exceed one")


def load_matured_issuances(
    *,
    ledger_path: str | Path,
    source_origin: str,
    as_of,
) -> dict:
    """Read matured issued forecasts from the persistent ledger."""

    path = Path(ledger_path).resolve()

    if not path.is_file():
        raise FileNotFoundError("Forecast issuance ledger not found")

    grouped = defaultdict(dict)

    with closing(
        sqlite3.connect(
            path.as_uri() + "?mode=ro",
            uri=True,
        )
    ) as connection:
        issued_ids = connection.execute(
            """
            SELECT prediction_id
            FROM forecast_issuances
            ORDER BY prediction_id
            """
        ).fetchall()

        for (prediction_id,) in issued_ids:
            receipt = ledger.load_stored_receipt(
                connection,
                prediction_id,
            )

            if receipt is None:
                raise ValueError("Missing recorded forecast issuance")

            if receipt["source_origin"] != source_origin:
                continue

            target_at = parse_timestamp(receipt["target_at"])

            issued_at = parse_timestamp(receipt["issued_at"])

            if target_at > as_of or issued_at > as_of:
                continue

            prediction = receipt["prediction"]

            key = calibration_group_key(prediction)

            candidate = {
                "prediction": prediction,
                "issued_at": receipt["issued_at"],
                "receipt_sha256": receipt["receipt_sha256"],
            }

            existing = grouped[key].get(target_at)

            # Preserve one independent target per forecast
            # contract using the earliest recorded issuance.

            if existing is None:
                grouped[key][target_at] = candidate

                continue

            candidate_rank = (
                issued_at,
                prediction["prediction_id"],
            )

            existing_rank = (
                parse_timestamp(existing["issued_at"]),
                existing["prediction"]["prediction_id"],
            )

            if candidate_rank < existing_rank:
                grouped[key][target_at] = candidate

    return {
        key: [targets[target] for target in sorted(targets)] for key, targets in grouped.items()
    }


def calculate_window_metrics(
    *,
    issuances: list[dict],
    samples_by_prediction: dict,
) -> dict:
    """Calculate performance against verified actual observations."""

    target_count = len(issuances)

    errors = []

    signed_errors = []

    matched_model_errors = []

    persistence_errors = []

    actual_ids = set()

    matched_prediction_ids = []

    for issuance in issuances:
        prediction = issuance["prediction"]

        prediction_id = prediction["prediction_id"]

        sample = samples_by_prediction.get(prediction_id)

        if sample is None:
            continue

        if sample["receipt_sha256"] != issuance["receipt_sha256"]:
            raise ValueError("Monitoring issuance receipt mismatch")

        if calibration_group_key(sample) != calibration_group_key(prediction):
            raise ValueError("Monitoring forecast contract mismatch")

        predicted = require_finite_number(
            prediction["predicted_value"],
            "Predicted value",
        )

        actual = require_finite_number(
            sample["actual_value"],
            "Actual value",
        )

        signed_error = actual - predicted

        absolute_error = abs(signed_error)

        if not math.isclose(
            absolute_error,
            sample["absolute_error"],
            rel_tol=1e-9,
            abs_tol=1e-12,
        ):
            raise ValueError("Monitoring residual mismatch")

        actual_id = sample["actual_observation_id"]

        if actual_id in actual_ids:
            continue

        actual_ids.add(actual_id)

        errors.append(absolute_error)

        signed_errors.append(signed_error)

        matched_prediction_ids.append(prediction_id)

        persistence = prediction.get("persistence_value")

        if persistence is not None:
            persistence = require_finite_number(
                persistence,
                "Persistence forecast",
            )

            persistence_errors.append(abs(actual - persistence))

            matched_model_errors.append(absolute_error)

    count = len(errors)

    mae = math.fsum(errors) / count if count else None

    rmse = math.sqrt(math.fsum(error**2 for error in errors) / count) if count else None

    mean_signed_error = math.fsum(signed_errors) / count if count else None

    persistence_count = len(persistence_errors)

    persistence_mae = (
        math.fsum(persistence_errors) / persistence_count if persistence_count else None
    )

    matched_model_mae = (
        math.fsum(matched_model_errors) / persistence_count if persistence_count else None
    )

    persistence_skill = (
        1.0 - matched_model_mae / persistence_mae
        if (persistence_mae is not None and persistence_mae > 0)
        else None
    )

    targets = [parse_timestamp(issuance["prediction"]["target_at"]) for issuance in issuances]

    return {
        "issued_target_count": target_count,
        "verified_actual_count": count,
        "unresolved_target_count": target_count - count,
        "actual_coverage": (count / target_count if target_count else None),
        "first_target_at": (min(targets).isoformat() if targets else None),
        "last_target_at": (max(targets).isoformat() if targets else None),
        "mae": mae,
        "rmse": rmse,
        "mean_signed_error": mean_signed_error,
        "maximum_absolute_error": (max(errors) if errors else None),
        "persistence_comparison_count": persistence_count,
        "matched_model_mae": matched_model_mae,
        "persistence_mae": persistence_mae,
        "persistence_skill": persistence_skill,
        "matched_prediction_ids": matched_prediction_ids,
    }


def assess_performance_drift(
    *,
    reference: dict,
    recent: dict,
    minimum_samples: int,
    minimum_coverage: float,
    drift_mae_ratio: float,
) -> dict:
    """Identify development performance degradation signals."""

    result = {
        "status": INSUFFICIENT,
        "recent_to_reference_mae_ratio": None,
        "mae_change_percent": None,
        "drift_review_required": False,
        "model_diagnosis": "NOT_ESTABLISHED",
        "retraining_authorized": False,
        "champion_replacement_authorized": False,
        "production_approval": False,
    }

    for window in (reference, recent):
        if window["verified_actual_count"] < minimum_samples:
            return result

        coverage = window["actual_coverage"]

        if coverage is None or coverage < minimum_coverage:
            return result

        if window["mae"] is None:
            return result

    reference_mae = reference["mae"]

    recent_mae = recent["mae"]

    if reference_mae == 0.0:
        if recent_mae == 0.0:
            result["status"] = STABLE

        else:
            result["status"] = ZERO_REFERENCE

            result["drift_review_required"] = True

        return result

    ratio = recent_mae / reference_mae

    result["recent_to_reference_mae_ratio"] = ratio

    result["mae_change_percent"] = (ratio - 1.0) * 100.0

    if ratio >= drift_mae_ratio:
        result["status"] = DRIFT

        result["drift_review_required"] = True

    else:
        result["status"] = STABLE

    return result


def build_operational_performance_report(
    *,
    ledger_path: str | Path,
    reconciliation_reports: list[dict],
    source_origin: str,
    as_of,
    reference_window_size: int = DEFAULT_REFERENCE_WINDOW_SIZE,
    recent_window_size: int = DEFAULT_RECENT_WINDOW_SIZE,
    minimum_samples: int = DEFAULT_MINIMUM_SAMPLES,
    minimum_coverage: float = DEFAULT_MINIMUM_COVERAGE,
    drift_mae_ratio: float = DEFAULT_DRIFT_MAE_RATIO,
) -> dict:
    """Monitor each independently identified operational model."""

    validate_monitoring_policy(
        reference_window_size=reference_window_size,
        recent_window_size=recent_window_size,
        minimum_samples=minimum_samples,
        minimum_coverage=minimum_coverage,
        drift_mae_ratio=drift_mae_ratio,
    )

    if source_origin not in {
        "PHYSICAL_DEMO",
        "SIMULATED",
        "SYNTHETIC",
    }:
        raise ValueError("Unsupported monitoring source")

    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("Monitoring cutoff must be timezone-aware")

    if as_of > ledger.utc_now():
        raise ValueError("Monitoring cutoff is in the future")

    grouped_issuances = load_matured_issuances(
        ledger_path=ledger_path,
        source_origin=source_origin,
        as_of=as_of,
    )

    samples, evidence_statistics = collect_calibration_evidence(
        reconciliation_reports=reconciliation_reports,
        ledger_path=ledger_path,
        source_origin=source_origin,
        cutoff=as_of,
    )

    samples_by_prediction = {sample["prediction_id"]: sample for sample in samples}

    groups = []

    for key in sorted(grouped_issuances):
        issuances = grouped_issuances[key]

        recent_issuances = issuances[-recent_window_size:]

        reference_issuances = issuances[
            -(recent_window_size + reference_window_size) : -recent_window_size
        ]

        reference = calculate_window_metrics(
            issuances=reference_issuances,
            samples_by_prediction=samples_by_prediction,
        )

        recent = calculate_window_metrics(
            issuances=recent_issuances,
            samples_by_prediction=samples_by_prediction,
        )

        assessment = assess_performance_drift(
            reference=reference,
            recent=recent,
            minimum_samples=minimum_samples,
            minimum_coverage=minimum_coverage,
            drift_mae_ratio=drift_mae_ratio,
        )

        group = {
            **group_identity(key),
            "matured_unique_target_count": len(issuances),
            "reference_window": reference,
            "recent_window": recent,
            **assessment,
        }

        group["monitoring_group_sha256"] = canonical_sha256(group)

        groups.append(group)

    review_count = sum(group["drift_review_required"] for group in groups)

    insufficient_count = sum(group["status"] == INSUFFICIENT for group in groups)

    stable_count = sum(group["status"] == STABLE for group in groups)

    if not groups:
        status = "NO_MATURED_ISSUED_FORECASTS"

    elif review_count:
        status = "PERFORMANCE_REVIEW_REQUIRED"

    elif insufficient_count:
        status = "INSUFFICIENT_MONITORING_EVIDENCE"

    else:
        status = "DEVELOPMENT_PERFORMANCE_MONITORED"

    report = {
        "monitor_version": MONITOR_VERSION,
        "status": status,
        "source_origin": source_origin,
        "monitored_as_of": as_of.isoformat(),
        "monitoring_policy": {
            "reference_window_size": reference_window_size,
            "recent_window_size": recent_window_size,
            "minimum_samples": minimum_samples,
            "minimum_coverage": minimum_coverage,
            "drift_mae_ratio": drift_mae_ratio,
            "window_basis": "MATURED_UNIQUE_FORECAST_TARGETS",
        },
        "input_reconciliation_report_count": (len(reconciliation_reports)),
        "matured_unique_target_count": sum(
            len(issuances) for issuances in grouped_issuances.values()
        ),
        "eligible_unique_actual_sample_count": len(samples),
        "monitoring_group_count": len(groups),
        "stable_group_count": stable_count,
        "insufficient_evidence_group_count": insufficient_count,
        "drift_review_group_count": review_count,
        "evidence_statistics": evidence_statistics,
        "groups": groups,
        "drift_review_required": review_count > 0,
        "root_cause_established": False,
        "interval_coverage_verified": False,
        "automatic_retraining_authorized": False,
        "champion_replacement_authorized": False,
        "automatic_learning_performed": False,
        "models_retrained": False,
        "risk_thresholds_adapted": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["performance_monitor_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    """Run development model performance monitoring."""

    parser = argparse.ArgumentParser(description="GeoNex C3 operational model performance monitor")

    parser.add_argument(
        "--ledger",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--source-origin",
        required=True,
    )

    parser.add_argument(
        "--reconciliation-reports",
        nargs="*",
        type=Path,
        default=[],
    )

    parser.add_argument(
        "--as-of",
        default=None,
    )

    parser.add_argument(
        "--reference-window-size",
        type=int,
        default=DEFAULT_REFERENCE_WINDOW_SIZE,
    )

    parser.add_argument(
        "--recent-window-size",
        type=int,
        default=DEFAULT_RECENT_WINDOW_SIZE,
    )

    parser.add_argument(
        "--minimum-samples",
        type=int,
        default=DEFAULT_MINIMUM_SAMPLES,
    )

    parser.add_argument(
        "--minimum-coverage",
        type=float,
        default=DEFAULT_MINIMUM_COVERAGE,
    )

    parser.add_argument(
        "--drift-mae-ratio",
        type=float,
        default=DEFAULT_DRIFT_MAE_RATIO,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    reports = [
        json.loads(path.read_text(encoding="utf-8-sig")) for path in args.reconciliation_reports
    ]

    report = build_operational_performance_report(
        ledger_path=args.ledger,
        reconciliation_reports=reports,
        source_origin=args.source_origin,
        as_of=(parse_timestamp(args.as_of) if args.as_of is not None else ledger.utc_now()),
        reference_window_size=args.reference_window_size,
        recent_window_size=args.recent_window_size,
        minimum_samples=args.minimum_samples,
        minimum_coverage=args.minimum_coverage,
        drift_mae_ratio=args.drift_mae_ratio,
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

    summary = {key: value for key, value in report.items() if key != "groups"}

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Operational performance report: {args.output}")


if __name__ == "__main__":
    main()
