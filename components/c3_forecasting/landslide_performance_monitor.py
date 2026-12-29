"""Monitor C3 landslide candidate forecasting performance."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
)

from components.c3_forecasting.landslide_forecast_ledger import (
    calculate_forecast_id,
)
from components.c3_forecasting.landslide_forecast_reconciliation import (
    RECONCILED,
    RECONCILIATION_VERSION,
    build_candidate_metrics,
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
from components.c3_forecasting.unified_forecast_timeline import (
    LANDSLIDE_TARGET_SEMANTICS,
    require_text,
    utc_datetime,
    validate_horizon,
    validate_score,
)
from shared.enums import SourceOrigin

MONITOR_VERSION = "landslide-performance-monitor-1.0.0"

DEFAULT_POLICY_PATH = Path(__file__).with_name("landslide_performance_policy.json")

INSUFFICIENT = "INSUFFICIENT_CANDIDATE_EVIDENCE"

WITHIN_POLICY = "WITHIN_EXPLORATORY_PERFORMANCE_POLICY"

REVIEW_REQUIRED = "CANDIDATE_PERFORMANCE_REVIEW_REQUIRED"

GROUP_FIELDS = (
    "source_origin",
    "zone_id",
    "horizon_seconds",
    "group_id",
    "model",
    "artifact_sha256",
    "manifest_sha256",
    "calibration_sha256",
    "group_evaluation_sha256",
)

IMMUTABLE_FIELDS = (
    "forecast_id",
    "forecast_window_sha256",
    "parent_ledger_entry_sha256",
    "parent_inference_report_sha256",
    "source_origin",
    "zone_id",
    "snapshot_sha256",
    "forecast_origin",
    "target_at",
    "horizon_seconds",
    "first_recorded_at",
    "first_inference_as_of",
    "group_id",
    "model",
    "artifact_sha256",
    "manifest_sha256",
    "calibration_sha256",
    "group_evaluation_sha256",
    "raw_development_score",
    "calibrated_development_score",
)

ERROR_FIELDS = (
    "raw_signed_score_error",
    "raw_absolute_score_error",
    "raw_squared_score_error",
    "calibrated_signed_score_error",
    "calibrated_absolute_score_error",
    "calibrated_squared_score_error",
    "calibration_error_improvement",
)


class LandslidePerformancePolicy(BaseModel):
    """Configurable exploratory performance-screening policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = Field(
        default="landslide-performance-policy-1.0.0",
        min_length=1,
    )

    minimum_scored_examples: StrictInt = Field(
        default=30,
        gt=0,
    )

    minimum_positive_examples: StrictInt = Field(
        default=5,
        gt=0,
    )

    minimum_negative_examples: StrictInt = Field(
        default=5,
        gt=0,
    )

    minimum_unique_incidents: StrictInt = Field(
        default=5,
        gt=0,
    )

    minimum_unique_outcome_records: StrictInt = Field(
        default=10,
        gt=0,
    )

    minimum_scoring_coverage: float = Field(
        default=0.90,
        strict=True,
        allow_inf_nan=False,
        gt=0.0,
        le=1.0,
    )

    maximum_candidate_brier_score: float = Field(
        default=0.25,
        strict=True,
        allow_inf_nan=False,
        ge=0.0,
        le=1.0,
    )

    maximum_calibration_degradation: float = Field(
        default=0.02,
        strict=True,
        allow_inf_nan=False,
        ge=0.0,
        le=1.0,
    )


def load_landslide_performance_policy(
    path: str | Path | None = None,
) -> LandslidePerformancePolicy:
    """Load the configurable performance policy."""

    policy_path = Path(path) if path is not None else DEFAULT_POLICY_PATH

    return LandslidePerformancePolicy.model_validate_json(
        policy_path.read_text(
            encoding="utf-8-sig",
        )
    )


def same_number(
    actual,
    expected: float,
) -> bool:
    """Compare a stored numeric metric with its recalculated value."""

    if (
        isinstance(actual, bool)
        or not isinstance(actual, (int, float))
        or not math.isfinite(actual)
    ):
        return False

    return math.isclose(
        actual,
        expected,
        rel_tol=1e-12,
        abs_tol=1e-12,
    )


def validate_reconciliation_row(
    *,
    row: dict,
    report: dict,
) -> None:
    """Validate a reconciliation row before monitoring."""

    verify_document(
        row,
        "reconciliation_row_sha256",
    )

    if row["source_origin"] != report["source_origin"]:
        raise ValueError("Reconciliation row source mismatch")

    if row["parent_outcome_report_sha256"] != report["parent_outcome_report_sha256"]:
        raise ValueError("Reconciliation outcome parent mismatch")

    if row["outcome_catalog_id"] != report["outcome_catalog_id"]:
        raise ValueError("Outcome catalog identity mismatch")

    cutoff = parse_timestamp(report["reconciled_as_of"])

    if parse_timestamp(row["reconciled_as_of"]) != cutoff:
        raise ValueError("Reconciliation row cutoff mismatch")

    origin = parse_timestamp(row["forecast_origin"])

    target = parse_timestamp(row["target_at"])

    recorded = parse_timestamp(row["first_recorded_at"])

    inference_at = parse_timestamp(row["first_inference_as_of"])

    horizon = validate_horizon(row["horizon_seconds"])

    if target != origin + timedelta(seconds=horizon):
        raise ValueError("Reconciliation forecast horizon mismatch")

    if not (origin <= inference_at <= recorded <= cutoff):
        raise ValueError("Invalid reconciliation forecast chronology")

    if inference_at >= target:
        raise ValueError("Original inference was not issued before target")

    if row["target_matured"] is not (target <= cutoff):
        raise ValueError("Reconciliation target maturity mismatch")

    if row["future_outcome_review_eligible"] is not (recorded < target):
        raise ValueError("Future outcome review eligibility mismatch")

    if row["full_window_prospective_at_recording"] is not (recorded <= origin):
        raise ValueError("Prospective forecast timing mismatch")

    if row["target_semantics"] != LANDSLIDE_TARGET_SEMANTICS:
        raise ValueError("Unsupported forecast target semantics")

    if row["window_start_inclusive"] is not True or row["window_end_inclusive"] is not False:
        raise ValueError("Invalid forecast target boundaries")

    if calculate_forecast_id(row) != row["forecast_id"]:
        raise ValueError("Reconciliation forecast identity mismatch")

    for field in GROUP_FIELDS:
        if field != "horizon_seconds":
            require_text(
                row[field],
                field,
            )

    for field in (
        "independent_outcome_verification_completed",
        "field_probability_verified",
        "decision_threshold_validated",
        "automatic_learning_authorized",
        "training_authorized",
        "automatic_warning_authorized",
        "production_approval",
    ):
        if row.get(field) is not False:
            raise ValueError(f"Unsupported reconciliation authorization: {field}")

    if row["classification_result"] is not None or row["classification_threshold"] is not None:
        raise ValueError("Unvalidated classification result")

    raw = validate_score(
        row["raw_development_score"],
        "raw_development_score",
    )

    calibrated = validate_score(
        row["calibrated_development_score"],
        "calibrated_development_score",
    )

    label = row["candidate_actual_outcome"]

    if label is not None:
        if type(label) is not int or label not in (0, 1):
            raise ValueError("Invalid candidate outcome")

        if row["label_available_at"] is None:
            raise ValueError("Candidate outcome availability is missing")

        if parse_timestamp(row["label_available_at"]) > cutoff:
            raise ValueError("Candidate outcome is from the future")

    if row["candidate_outcome_available"] is not (label is not None):
        raise ValueError("Candidate outcome availability mismatch")

    signed_eligibility = row["candidate_scoring_eligible"]

    if type(signed_eligibility) is not bool:
        raise ValueError("Invalid candidate scoring eligibility")

    if not signed_eligibility:
        if row["status"] == RECONCILED:
            raise ValueError("Reconciled status requires scoring eligibility")

        if any(row[field] is not None for field in ERROR_FIELDS):
            raise ValueError("Unscored forecast contains error metrics")

        return

    if row["status"] != RECONCILED:
        raise ValueError("Scored forecast must be reconciled")

    if label is None:
        raise ValueError("Scored forecast is missing its outcome")

    if not (recorded < target <= cutoff):
        raise ValueError("Scored forecast is not chronologically eligible")

    if not report["outcome_catalog_eligible"]:
        raise ValueError("Scored forecast has an ineligible outcome catalog")

    if not row["outcome_record_ids"]:
        raise ValueError("Scored forecast has no outcome evidence")

    if len(row["outcome_record_ids"]) != len(row["outcome_record_sha256_values"]):
        raise ValueError("Outcome evidence provenance count mismatch")

    if label == 1 and not row["incident_ids"]:
        raise ValueError("Positive outcome has no incident identity")

    if label == 0 and row["incident_ids"]:
        raise ValueError("Negative outcome contains incident identities")

    scoring_available_at = parse_timestamp(row["candidate_scoring_available_at"])

    label_available_at = parse_timestamp(row["label_available_at"])

    catalog_imported_at = parse_timestamp(report["outcome_catalog_imported_as_of"])

    if not (
        max(
            target,
            recorded,
            label_available_at,
            catalog_imported_at,
        )
        <= scoring_available_at
        <= cutoff
    ):
        raise ValueError("Invalid candidate scoring availability")

    pre_recording = row["pre_recording_assessment"]

    if not isinstance(
        pre_recording,
        dict,
    ):
        raise ValueError("Missing pre-recording assessment")

    if recorded <= origin:
        if row["evaluation_timing_stratum"] != "FULL_WINDOW_PROSPECTIVE":
            raise ValueError("Incorrect full-window timing stratum")

        if pre_recording["coverage_required"] is not False:
            raise ValueError("Invalid full-window coverage requirement")

    else:
        if row["evaluation_timing_stratum"] != (
            "DELAYED_RECORDING_WITH_DOCUMENTED_PRE_RECORDING_NON_EVENT_COVERAGE"
        ):
            raise ValueError("Incorrect delayed-recording timing stratum")

        if (
            pre_recording["pre_recording_coverage_complete"] is not True
            or pre_recording["pre_recording_event_detected"] is not False
            or not pre_recording["outcome_record_ids"]
        ):
            raise ValueError("Delayed forecast lacks pre-recording coverage")

        pre_available = parse_timestamp(pre_recording["evidence_available_at"])

        if pre_available > scoring_available_at:
            raise ValueError("Pre-recording evidence was unavailable")

    raw_error = raw - label

    calibrated_error = calibrated - label

    expected_metrics = {
        "raw_signed_score_error": raw_error,
        "raw_absolute_score_error": abs(raw_error),
        "raw_squared_score_error": raw_error**2,
        "calibrated_signed_score_error": calibrated_error,
        "calibrated_absolute_score_error": abs(calibrated_error),
        "calibrated_squared_score_error": calibrated_error**2,
        "calibration_error_improvement": (raw_error**2 - calibrated_error**2),
    }

    for field, expected in expected_metrics.items():
        if not same_number(
            row[field],
            expected,
        ):
            raise ValueError(f"Incorrect score-error calculation: {field}")


def validate_reconciliation_report(
    report: dict,
) -> None:
    """Verify report integrity and all nested candidate outcomes."""

    verify_document(
        report,
        "reconciliation_report_sha256",
    )

    if report["reconciliation_version"] != RECONCILIATION_VERSION:
        raise ValueError("Unsupported reconciliation report version")

    cutoff = parse_timestamp(report["reconciled_as_of"])

    catalog_cutoff = parse_timestamp(report["outcome_catalog_imported_as_of"])

    if catalog_cutoff > cutoff:
        raise ValueError("Outcome catalog postdates reconciliation")

    for field in (
        "unknown_outcomes_assumed_negative",
        "missing_coverage_assumed_complete",
        "original_forecasts_modified",
        "candidate_metrics_are_field_accuracy",
        "automatic_retraining_authorized",
        "field_probability_verified",
        "automatic_warning_authorized",
        "production_approval",
    ):
        if report.get(field) is not False:
            raise ValueError(f"Unsupported reconciliation report claim: {field}")

    rows = report["rows"]

    if report["processed_forecast_count"] != len(rows):
        raise ValueError("Reconciliation processed forecast count mismatch")

    if report["matured_forecast_count"] != sum(row["target_matured"] for row in rows):
        raise ValueError("Reconciliation matured count mismatch")

    if report["scored_candidate_forecast_count"] != sum(
        row["candidate_scoring_eligible"] for row in rows
    ):
        raise ValueError("Reconciliation scored count mismatch")

    if report["candidate_outcome_count"] != sum(row["candidate_outcome_available"] for row in rows):
        raise ValueError("Reconciliation candidate outcome count mismatch")

    seen = set()

    for row in rows:
        validate_reconciliation_row(
            row=row,
            report=report,
        )

        forecast_id = row["forecast_id"]

        if forecast_id in seen:
            raise ValueError("Duplicate forecast within reconciliation report")

        seen.add(forecast_id)

    expected_counts = dict(sorted(Counter(row["status"] for row in rows).items()))

    if report["status_counts"] != expected_counts:
        raise ValueError("Reconciliation status counts mismatch")


def immutable_forecast_signature(
    row: dict,
) -> str:
    """Identify original forecast contents across report revisions."""

    return canonical_sha256({field: row[field] for field in IMMUTABLE_FIELDS})


def collect_latest_reconciliations(
    *,
    reports: list[dict],
    source_origin: str,
    as_of: datetime,
) -> tuple[list[dict], dict]:
    """Use the latest eligible reconciliation for each forecast."""

    unique_reports = {}

    future_reports = 0

    duplicate_reports = 0

    duplicate_forecasts = 0

    for report in reports:
        validate_reconciliation_report(report)

        if report["source_origin"] != source_origin:
            raise ValueError("Monitoring report source mismatch")

        if parse_timestamp(report["reconciled_as_of"]) > as_of:
            future_reports += 1

            continue

        checksum = report["reconciliation_report_sha256"]

        if checksum in unique_reports:
            duplicate_reports += 1

            continue

        unique_reports[checksum] = report

    latest = {}

    immutable_signatures = {}

    ordered_reports = sorted(
        unique_reports.values(),
        key=lambda item: (
            parse_timestamp(item["reconciled_as_of"]),
            item["reconciliation_report_sha256"],
        ),
    )

    for report in ordered_reports:
        for row in report["rows"]:
            forecast_id = row["forecast_id"]

            signature = immutable_forecast_signature(row)

            existing_signature = immutable_signatures.get(forecast_id)

            if existing_signature is not None and existing_signature != signature:
                raise ValueError("Original forecast changed across reconciliations")

            immutable_signatures[forecast_id] = signature

            existing = latest.get(forecast_id)

            if existing is not None:
                duplicate_forecasts += 1

                old_cutoff = parse_timestamp(existing["reconciled_as_of"])

                new_cutoff = parse_timestamp(row["reconciled_as_of"])

                if old_cutoff == new_cutoff and existing != row:
                    raise ValueError("Conflicting reconciliation revisions at same cutoff")

            latest[forecast_id] = row

    rows = sorted(
        latest.values(),
        key=lambda row: (
            row["zone_id"],
            parse_timestamp(row["target_at"]),
            row["forecast_id"],
        ),
    )

    metadata = {
        "input_reconciliation_report_count": len(reports),
        "unique_eligible_report_count": len(unique_reports),
        "duplicate_report_count": duplicate_reports,
        "excluded_future_report_count": future_reports,
        "repeated_forecast_revision_count": (duplicate_forecasts),
        "unique_forecast_count": len(rows),
        "parent_reconciliation_report_sha256_values": (sorted(unique_reports)),
        "latest_revision_per_forecast_used": True,
    }

    return (
        rows,
        metadata,
    )


def group_identity(
    row: dict,
) -> tuple:
    """Separate model versions, zones, horizons and timing strata."""

    timing = (
        "FULL_WINDOW_PROSPECTIVE"
        if row["full_window_prospective_at_recording"]
        else "DELAYED_RECORDING"
    )

    return (
        *(row[field] for field in GROUP_FIELDS),
        timing,
    )


def select_nonoverlapping_windows(
    rows: list[dict],
) -> list[dict]:
    """Select windows by earliest end, independently of their labels."""

    ordered = sorted(
        rows,
        key=lambda row: (
            parse_timestamp(row["target_at"]),
            parse_timestamp(row["forecast_origin"]),
            row["forecast_id"],
        ),
    )

    selected = []

    previous_end = None

    for row in ordered:
        start = parse_timestamp(row["forecast_origin"])

        end = parse_timestamp(row["target_at"])

        if previous_end is not None:
            if start < previous_end:
                continue

        selected.append(row)

        previous_end = end

    return selected


def summarize_monitoring_group(
    *,
    identity: tuple,
    rows: list[dict],
    policy: LandslidePerformancePolicy,
) -> dict:
    """Measure candidate performance within one exact forecast contract."""

    matured = [row for row in rows if row["target_matured"]]

    reviewable = [row for row in matured if row["future_outcome_review_eligible"]]

    # Select the evaluation sample before inspecting labels
    # or candidate scoring availability.

    selected = select_nonoverlapping_windows(reviewable)

    selected_ids = {row["forecast_id"] for row in selected}

    scored = [row for row in selected if row["candidate_scoring_eligible"]]

    metrics = build_candidate_metrics(scored)

    positive_count = metrics["positive_candidate_outcome_count"]

    negative_count = metrics["negative_candidate_outcome_count"]

    unique_incidents = {
        (
            row["outcome_catalog_id"],
            incident_id,
        )
        for row in scored
        if row["candidate_actual_outcome"] == 1
        for incident_id in row["incident_ids"]
    }

    unique_outcome_records = {
        (
            row["outcome_catalog_id"],
            record_id,
        )
        for row in scored
        for record_id in row["outcome_record_ids"]
    }

    coverage = len(scored) / len(selected) if selected else None

    insufficient_reasons = []

    if len(scored) < policy.minimum_scored_examples:
        insufficient_reasons.append("INSUFFICIENT_SCORED_EXAMPLES")

    if positive_count < policy.minimum_positive_examples:
        insufficient_reasons.append("INSUFFICIENT_POSITIVE_OUTCOMES")

    if negative_count < policy.minimum_negative_examples:
        insufficient_reasons.append("INSUFFICIENT_NEGATIVE_OUTCOMES")

    if len(unique_incidents) < policy.minimum_unique_incidents:
        insufficient_reasons.append("INSUFFICIENT_UNIQUE_INCIDENTS")

    if len(unique_outcome_records) < policy.minimum_unique_outcome_records:
        insufficient_reasons.append("INSUFFICIENT_UNIQUE_OUTCOME_RECORDS")

    if coverage is None or coverage < policy.minimum_scoring_coverage:
        insufficient_reasons.append("INSUFFICIENT_SCORING_COVERAGE")

    raw_brier = metrics["raw_candidate_brier_score"]

    calibrated_brier = metrics["calibrated_candidate_brier_score"]

    calibration_degradation = (
        calibrated_brier - raw_brier
        if (raw_brier is not None and calibrated_brier is not None)
        else None
    )

    performance_reasons = []

    if not insufficient_reasons:
        if calibrated_brier > policy.maximum_candidate_brier_score:
            performance_reasons.append("CANDIDATE_BRIER_SCORE_ABOVE_POLICY")

        if calibration_degradation > policy.maximum_calibration_degradation:
            performance_reasons.append("CALIBRATION_DEGRADATION_ABOVE_POLICY")

    if insufficient_reasons:
        status = INSUFFICIENT

    elif performance_reasons:
        status = REVIEW_REQUIRED

    else:
        status = WITHIN_POLICY

    group = {
        **dict(
            zip(
                GROUP_FIELDS,
                identity[:-1],
                strict=True,
            )
        ),
        "recording_timing_stratum": identity[-1],
        "status": status,
        "input_forecast_count": len(rows),
        "matured_forecast_count": len(matured),
        "pending_forecast_count": (len(rows) - len(matured)),
        "late_or_unreviewable_forecast_count": (len(matured) - len(reviewable)),
        "reviewable_forecast_count": len(reviewable),
        "nonoverlapping_window_count": len(selected),
        "overlapping_window_exclusion_count": (len(reviewable) - len(selected)),
        "scored_forecast_count": len(scored),
        "unscored_selected_window_count": (len(selected) - len(scored)),
        "unique_incident_count": len(unique_incidents),
        "unique_outcome_record_count": len(unique_outcome_records),
        "scoring_coverage": coverage,
        "candidate_metrics": metrics,
        "calibration_degradation": (calibration_degradation),
        "insufficient_evidence_reasons": (insufficient_reasons),
        "performance_review_reasons": (performance_reasons),
        "selected_forecast_ids": sorted(selected_ids),
        "scored_forecast_ids": sorted(row["forecast_id"] for row in scored),
        "overlap_excluded_forecast_ids": sorted(
            row["forecast_id"] for row in reviewable if row["forecast_id"] not in selected_ids
        ),
        "retraining_review_requested": (status == REVIEW_REQUIRED),
        "window_selection_uses_outcome_labels": False,
        "statistical_independence_verified": False,
        "field_performance_verified": False,
        "automatic_retraining_authorized": False,
        "production_approval": False,
    }

    group["monitoring_group_sha256"] = canonical_sha256(group)

    return group


def build_landslide_performance_report(
    *,
    reconciliation_reports: list[dict],
    source_origin: str,
    as_of: datetime,
    policy: LandslidePerformancePolicy | None = None,
) -> dict:
    """Build a point-in-time model performance screening report."""

    as_of = utc_datetime(as_of)

    source_origin = SourceOrigin(source_origin).value

    if policy is None:
        policy = load_landslide_performance_policy()

    rows, collection = collect_latest_reconciliations(
        reports=reconciliation_reports,
        source_origin=source_origin,
        as_of=as_of,
    )

    grouped = defaultdict(list)

    for row in rows:
        grouped[group_identity(row)].append(row)

    groups = [
        summarize_monitoring_group(
            identity=identity,
            rows=group_rows,
            policy=policy,
        )
        for identity, group_rows in sorted(grouped.items())
    ]

    counts = Counter(group["status"] for group in groups)

    review_groups = [group for group in groups if group["status"] == REVIEW_REQUIRED]

    if not groups:
        status = "NO_FORECASTS_TO_MONITOR"

    elif review_groups:
        status = "PERFORMANCE_REVIEW_REQUIRED"

    elif counts[INSUFFICIENT] == len(groups):
        status = "INSUFFICIENT_CANDIDATE_EVIDENCE"

    elif counts[INSUFFICIENT]:
        status = "PARTIAL_PERFORMANCE_EVIDENCE"

    else:
        status = "WITHIN_EXPLORATORY_PERFORMANCE_POLICY"

    report = {
        "monitor_version": MONITOR_VERSION,
        "status": status,
        "source_origin": source_origin,
        "monitored_as_of": as_of.isoformat(),
        "policy": policy.model_dump(mode="json"),
        "policy_sha256": canonical_sha256(policy.model_dump(mode="json")),
        **collection,
        "total_monitoring_group_count": len(groups),
        "insufficient_evidence_group_count": (counts[INSUFFICIENT]),
        "within_policy_group_count": (counts[WITHIN_POLICY]),
        "review_required_group_count": (counts[REVIEW_REQUIRED]),
        "total_nonoverlapping_window_count": sum(
            group["nonoverlapping_window_count"] for group in groups
        ),
        "total_scored_group_window_count": sum(group["scored_forecast_count"] for group in groups),
        "total_overlapping_window_exclusion_count": sum(
            group["overlapping_window_exclusion_count"] for group in groups
        ),
        "available_monitored_horizons_seconds": sorted(
            {group["horizon_seconds"] for group in groups if group["scored_forecast_count"] > 0}
        ),
        "performance_policy_passed_horizons_seconds": sorted(
            {group["horizon_seconds"] for group in groups if group["status"] == WITHIN_POLICY}
        ),
        "retraining_review_requested": bool(review_groups),
        "groups": groups,
        "dynamic_horizon_enabled": True,
        "overlapping_windows_screened": True,
        "cross_group_dependence_adjusted": False,
        "statistical_independence_verified": False,
        "independent_outcome_verification_completed": False,
        "field_performance_verified": False,
        "automatic_retraining_authorized": False,
        "models_retrained": False,
        "champion_model_replaced": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["performance_report_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    """Run landslide candidate performance monitoring."""

    parser = argparse.ArgumentParser(description=("Monitor C3 landslide candidate performance."))

    parser.add_argument(
        "--reports",
        required=True,
        nargs="+",
    )

    parser.add_argument(
        "--source-origin",
        required=True,
    )

    parser.add_argument(
        "--policy",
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

    reports = [
        json.loads(
            Path(path).read_text(
                encoding="utf-8-sig",
            )
        )
        for path in arguments.reports
    ]

    as_of = parse_timestamp(arguments.as_of) if arguments.as_of is not None else datetime.now(UTC)

    report = build_landslide_performance_report(
        reconciliation_reports=reports,
        source_origin=arguments.source_origin,
        as_of=as_of,
        policy=load_landslide_performance_policy(arguments.policy),
    )

    output = Path(arguments.output)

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

    summary = {
        field: value
        for field, value in report.items()
        if field
        not in (
            "groups",
            "parent_reconciliation_report_sha256_values",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(f"Landslide performance report: {output}")


if __name__ == "__main__":
    main()
