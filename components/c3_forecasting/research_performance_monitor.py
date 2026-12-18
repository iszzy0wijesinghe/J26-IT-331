"""Research forecast performance monitoring for GeoNex C3."""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import fmean

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting.research_forecast_reconciliation import (
    parse_timestamp,
)
from components.c3_forecasting.research_identity import (
    fingerprint,
)

MONITOR_VERSION = "1.0.0"


class PerformancePolicy(BaseModel):
    """Configurable research performance monitoring requirements."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
    )

    policy_version: str = Field(min_length=1)

    minimum_examples: int = Field(gt=0)

    minimum_unique_targets: int = Field(gt=0)

    minimum_unique_origins: int = Field(gt=0)

    minimum_coverage: float = Field(
        gt=0,
        le=1,
    )

    maximum_mae: float = Field(gt=0)

    maximum_outside_tolerance_rate: float = Field(
        ge=0,
        le=1,
    )


def finite_number(
    value,
    *,
    name: str,
) -> float:
    """Validate a finite numerical metric."""

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Invalid numerical value: {name}")

    return float(value)


def validate_reconciliation_record(
    record: dict,
) -> None:
    """Verify reconciliation integrity and numerical consistency."""

    payload = dict(record)

    reconciliation_id = payload.pop(
        "reconciliation_id",
        None,
    )

    expected_id = "research-reconciliation:" + fingerprint(payload)

    if reconciliation_id != expected_id:
        raise ValueError("Reconciliation identity mismatch")

    if (
        record["assessment_context"] != "RETROSPECTIVE"
        or record["source_origin"] != "EXTERNAL"
        or record["production_approval"] is not False
    ):
        raise ValueError("Research reconciliation required")

    origin = parse_timestamp(record["forecast_origin"])

    target = parse_timestamp(record["target_at"])

    mature_at = parse_timestamp(record["target_mature_at"])

    reconciled_as_of = parse_timestamp(record["reconciled_as_of"])

    horizon = record["horizon_seconds"]

    if type(horizon) is not int or horizon <= 0:
        raise ValueError("Invalid reconciliation horizon")

    if target != origin + timedelta(seconds=horizon):
        raise ValueError("Reconciliation target timing mismatch")

    if reconciled_as_of < origin or mature_at < target:
        raise ValueError("Invalid reconciliation timestamps")

    tolerance = finite_number(
        record["absolute_tolerance"],
        name="absolute_tolerance",
    )

    if tolerance < 0:
        raise ValueError("Negative reconciliation tolerance")

    status = record["status"]

    valid_statuses = {
        "RECONCILED",
        "PENDING",
        "NO_ELIGIBLE_ACTUAL",
        "AMBIGUOUS_ACTUAL",
        "FORECAST_UNAVAILABLE",
    }

    if status not in valid_statuses:
        raise ValueError("Unknown reconciliation status")

    if status != "RECONCILED":
        if any(
            record[field] is not None
            for field in (
                "actual_value",
                "actual_observation_id",
                "signed_error",
                "absolute_error",
                "outcome",
            )
        ):
            raise ValueError("Unresolved forecast contains scored evidence")

        return

    if reconciled_as_of < mature_at:
        raise ValueError("Forecast reconciled before maturity")

    if not record["actual_observation_id"]:
        raise ValueError("Actual observation identity missing")

    observed_at = parse_timestamp(record["actual_observed_at"])

    available_at = parse_timestamp(record["actual_assumed_available_at"])

    if observed_at <= origin or available_at < observed_at or available_at > reconciled_as_of:
        raise ValueError("Actual observation timing mismatch")

    window_start = parse_timestamp(record["target_window_start"])

    window_end = parse_timestamp(record["target_window_end"])

    if not (window_start <= observed_at <= window_end):
        raise ValueError("Actual observation outside reconciliation window")

    predicted = finite_number(
        record["predicted_value"],
        name="predicted_value",
    )

    actual = finite_number(
        record["actual_value"],
        name="actual_value",
    )

    signed_error = actual - predicted

    absolute_error = abs(signed_error)

    if not math.isfinite(absolute_error):
        raise ValueError("Non-finite reconciliation error")

    if record["signed_error"] != signed_error or record["absolute_error"] != absolute_error:
        raise ValueError("Reconciliation error calculation mismatch")

    if record["alignment_error_seconds"] != (observed_at - target).total_seconds():
        raise ValueError("Reconciliation alignment mismatch")

    if signed_error == 0.0:
        expected_outcome = "EXACT_MATCH"

    elif absolute_error <= tolerance:
        expected_outcome = "WITHIN_TOLERANCE"

    else:
        expected_outcome = "OUTSIDE_TOLERANCE"

    if record["outcome"] != expected_outcome:
        raise ValueError("Reconciliation outcome mismatch")


def monitoring_group(
    record: dict,
) -> tuple:
    """Keep incompatible evaluation contexts separate."""

    return (
        record["split_sha256"],
        record["source_origin"],
        record["zone_id"],
        record["sensor_instance_id"],
        record["family"],
        record["unit"],
        record["horizon_seconds"],
        record["forecast_method"],
        record["model_id"],
        record["alignment_policy"],
        record["target_tolerance_seconds"],
        record["assumed_availability_delay_seconds"],
        record["absolute_tolerance"],
    )


def original_forecast_signature(
    record: dict,
) -> str:
    """Bind repeated reconciliations to the same original forecast."""

    return fingerprint(
        {
            "group": monitoring_group(record),
            "forecast_id": record["forecast_id"],
            "forecast_origin": (record["forecast_origin"]),
            "target_at": record["target_at"],
            "target_mature_at": (record["target_mature_at"]),
            "predicted_value": (record["predicted_value"]),
        }
    )


def merge_reconciliation_versions(
    first: dict,
    second: dict,
) -> dict:
    """Keep the latest consistent reconciliation for one forecast."""

    if original_forecast_signature(first) != original_forecast_signature(second):
        raise ValueError("Conflicting original forecast or comparison policy")

    first_time = parse_timestamp(first["reconciled_as_of"])

    second_time = parse_timestamp(second["reconciled_as_of"])

    if first_time == second_time:
        if first["reconciliation_id"] != second["reconciliation_id"]:
            raise ValueError("Conflicting reconciliation at identical time")

        return first

    earlier, later = (first, second) if first_time < second_time else (second, first)

    if earlier["status"] == "RECONCILED":
        if later["status"] != "RECONCILED":
            raise ValueError("Reconciled forecast cannot silently regress")

        for field in (
            "actual_observation_id",
            "actual_observed_at",
            "actual_value",
        ):
            if earlier[field] != later[field]:
                raise ValueError("Conflicting actual observation revision")

    return later


def collect_reconciliations(
    reports: list[dict],
    *,
    as_of: datetime,
) -> list[dict]:
    """Collect unique forecast evaluations available by a cutoff."""

    as_of = parse_timestamp(as_of)

    latest_by_forecast = {}

    for report in reports:
        if (
            report["assessment_context"] != "RETROSPECTIVE"
            or report["production_approval"] is not False
        ):
            raise ValueError("Research reconciliation report required")

        reconciliations = report["reconciliations"]

        if report["total_forecasts"] != len(reconciliations):
            raise ValueError("Reconciliation report accounting mismatch")

        for record in reconciliations:
            validate_reconciliation_record(record)

            if (
                record["split_sha256"] != report["split_sha256"]
                or record["zone_id"] != report["zone_id"]
                or parse_timestamp(record["reconciled_as_of"])
                != parse_timestamp(report["reconciled_as_of"])
            ):
                raise ValueError("Reconciliation report identity mismatch")

            if parse_timestamp(record["reconciled_as_of"]) > as_of:
                continue

            forecast_id = record["forecast_id"]

            existing = latest_by_forecast.get(forecast_id)

            if existing is None:
                latest_by_forecast[forecast_id] = record

            else:
                latest_by_forecast[forecast_id] = merge_reconciliation_versions(
                    existing,
                    record,
                )

    return sorted(
        latest_by_forecast.values(),
        key=lambda item: (
            parse_timestamp(item["forecast_origin"]),
            item["forecast_id"],
        ),
    )


def evaluate_performance_group(
    records: list[dict],
    *,
    as_of: datetime,
    policy: PerformancePolicy,
) -> dict:
    """Evaluate one compatible sensor and forecast-horizon group."""

    if not records:
        raise ValueError("Empty performance monitoring group")

    group = monitoring_group(records[0])

    if any(monitoring_group(record) != group for record in records):
        raise ValueError("Mixed performance monitoring groups")

    matured = [record for record in records if parse_timestamp(record["target_mature_at"]) <= as_of]

    scored = [record for record in matured if record["status"] == "RECONCILED"]

    unique_targets = {record["actual_observation_id"] for record in scored}

    unique_origins = {parse_timestamp(record["forecast_origin"]) for record in scored}

    absolute_errors = [record["absolute_error"] for record in scored]

    signed_errors = [record["signed_error"] for record in scored]

    exact_matches = sum(record["outcome"] == "EXACT_MATCH" for record in scored)

    within_tolerance = sum(record["outcome"] == "WITHIN_TOLERANCE" for record in scored)

    outside_tolerance = sum(record["outcome"] == "OUTSIDE_TOLERANCE" for record in scored)

    scored_count = len(scored)

    matured_count = len(matured)

    coverage = scored_count / matured_count if matured_count else None

    mae = fmean(absolute_errors) if scored_count else None

    rmse = math.hypot(*absolute_errors) / math.sqrt(scored_count) if scored_count else None

    mean_error = fmean(signed_errors) if scored_count else None

    outside_rate = outside_tolerance / scored_count if scored_count else None

    matched_rate = (exact_matches + within_tolerance) / scored_count if scored_count else None

    evidence_reasons = []

    if scored_count < policy.minimum_examples:
        evidence_reasons.append("insufficient_reconciled_examples")

    if len(unique_targets) < policy.minimum_unique_targets:
        evidence_reasons.append("insufficient_unique_actual_targets")

    if len(unique_origins) < policy.minimum_unique_origins:
        evidence_reasons.append("insufficient_unique_forecast_origins")

    performance_issues = []

    if coverage is not None and coverage < policy.minimum_coverage:
        performance_issues.append("insufficient_reconciliation_coverage")

    if mae is not None and mae > policy.maximum_mae:
        performance_issues.append("maximum_mae_exceeded")

    if outside_rate is not None and outside_rate > policy.maximum_outside_tolerance_rate:
        performance_issues.append("outside_tolerance_rate_exceeded")

    if evidence_reasons:
        status = "INSUFFICIENT_EVIDENCE"

        action = "COLLECT_MORE_EVIDENCE"

    elif performance_issues:
        status = "REVIEW_REQUIRED"

        model_error_issues = {
            "maximum_mae_exceeded",
            "outside_tolerance_rate_exceeded",
        }

        if model_error_issues.intersection(performance_issues):
            action = "REVIEW_MODEL_AND_DATA"

        else:
            action = "INVESTIGATE_DATA_COVERAGE"

    else:
        status = "WITHIN_RESEARCH_POLICY"

        action = "CONTINUE_MONITORING"

    reference = records[0]

    return {
        "monitoring_group_id": fingerprint(group),
        "split_sha256": (reference["split_sha256"]),
        "source_origin": (reference["source_origin"]),
        "zone_id": reference["zone_id"],
        "sensor_instance_id": (reference["sensor_instance_id"]),
        "family": reference["family"],
        "unit": reference["unit"],
        "horizon_seconds": (reference["horizon_seconds"]),
        "forecast_method": (reference["forecast_method"]),
        "model_id": reference["model_id"],
        "alignment_policy": (reference["alignment_policy"]),
        "absolute_tolerance": (reference["absolute_tolerance"]),
        "policy": policy.model_dump(mode="json"),
        "total_forecasts": len(records),
        "matured_forecasts": matured_count,
        "not_yet_matured_forecasts": (len(records) - matured_count),
        "reconciled_forecasts": scored_count,
        "matured_unresolved_forecasts": (matured_count - scored_count),
        "unique_actual_targets": len(unique_targets),
        "unique_forecast_origins": len(unique_origins),
        "coverage": coverage,
        "mae": mae,
        "rmse": rmse,
        "mean_signed_error": mean_error,
        "exact_matches": exact_matches,
        "within_tolerance": within_tolerance,
        "outside_tolerance": outside_tolerance,
        "within_or_exact_rate": matched_rate,
        "outside_tolerance_rate": outside_rate,
        "status": status,
        "recommended_action": action,
        "evidence_reasons": evidence_reasons,
        "performance_issues": performance_issues,
        "forecast_ids": [record["forecast_id"] for record in records],
        "reconciliation_ids": [record["reconciliation_id"] for record in records],
        "automatic_retraining_authorized": False,
        "production_approval": False,
    }


def build_performance_report(
    *,
    reports: list[dict],
    as_of: datetime,
    policies: dict[
        tuple[str, str],
        PerformancePolicy,
    ],
) -> dict:
    """Aggregate retrospective forecasting performance evidence."""

    as_of = parse_timestamp(as_of)

    unique_records = collect_reconciliations(
        reports,
        as_of=as_of,
    )

    groups = defaultdict(list)

    for record in unique_records:
        groups[monitoring_group(record)].append(record)

    results = []

    for records in groups.values():
        reference = records[0]

        policy_key = (
            reference["family"],
            reference["unit"],
        )

        if policy_key not in policies:
            raise ValueError(f"Missing monitoring policy for {policy_key[0]}/{policy_key[1]}")

        result = evaluate_performance_group(
            records,
            as_of=as_of,
            policy=policies[policy_key],
        )

        results.append(result)

    results.sort(
        key=lambda item: (
            item["zone_id"],
            item["sensor_instance_id"],
            item["horizon_seconds"],
            item["model_id"],
            item["monitoring_group_id"],
        )
    )

    return {
        "monitor_version": MONITOR_VERSION,
        "assessment_context": "RETROSPECTIVE",
        "as_of": as_of.isoformat(),
        "input_report_count": len(reports),
        "unique_forecasts": len(unique_records),
        "total_monitoring_groups": len(results),
        "insufficient_evidence_groups": sum(
            result["status"] == "INSUFFICIENT_EVIDENCE" for result in results
        ),
        "within_research_policy_groups": sum(
            result["status"] == "WITHIN_RESEARCH_POLICY" for result in results
        ),
        "review_required_groups": sum(result["status"] == "REVIEW_REQUIRED" for result in results),
        "groups": results,
        "automatic_retraining_authorized": False,
        "production_approval": False,
    }


def main() -> None:
    """Monitor one or more research reconciliation reports."""

    parser = argparse.ArgumentParser(
        description=("GeoNex C3 research forecast performance monitor")
    )

    parser.add_argument(
        "--report",
        type=Path,
        action="append",
        required=True,
    )

    parser.add_argument(
        "--as-of",
        type=parse_timestamp,
        required=True,
    )

    parser.add_argument(
        "--family",
        required=True,
    )

    parser.add_argument(
        "--unit",
        required=True,
    )

    parser.add_argument(
        "--policy-version",
        required=True,
    )

    parser.add_argument(
        "--minimum-examples",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--minimum-unique-targets",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--minimum-unique-origins",
        type=int,
        required=True,
    )

    parser.add_argument(
        "--minimum-coverage",
        type=float,
        required=True,
    )

    parser.add_argument(
        "--maximum-mae",
        type=float,
        required=True,
    )

    parser.add_argument(
        "--maximum-outside-rate",
        type=float,
        required=True,
    )

    args = parser.parse_args()

    reports = [json.loads(path.read_text(encoding="utf-8-sig")) for path in args.report]

    policy = PerformancePolicy(
        policy_version=args.policy_version,
        minimum_examples=args.minimum_examples,
        minimum_unique_targets=(args.minimum_unique_targets),
        minimum_unique_origins=(args.minimum_unique_origins),
        minimum_coverage=args.minimum_coverage,
        maximum_mae=args.maximum_mae,
        maximum_outside_tolerance_rate=(args.maximum_outside_rate),
    )

    result = build_performance_report(
        reports=reports,
        as_of=args.as_of,
        policies={
            (
                args.family,
                args.unit,
            ): policy,
        },
    )

    print(
        json.dumps(
            result,
            indent=4,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
