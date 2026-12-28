"""Reconcile recorded landslide forecasts with documented outcomes."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from math import fsum
from pathlib import Path

from components.c3_forecasting.landslide_forecast_ledger import (
    DEFAULT_LEDGER_PATH,
    calculate_forecast_id,
    load_ledger_forecasts,
)
from components.c3_forecasting.landslide_outcome_adapter import (
    ADAPTER_VERSION,
    EVENT,
    NO_EVENT,
)
from components.c3_forecasting.landslide_target_alignment import (
    align_outcome_window,
    full_non_event_coverage,
    intervals_overlap,
    record_available,
    record_end,
    record_start,
    verify_outcome_catalog,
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
    LANDSLIDE_AVAILABLE_STATUS,
    LANDSLIDE_TARGET_SEMANTICS,
    require_text,
    utc_datetime,
    validate_horizon,
    validate_score,
)
from shared.enums import SourceOrigin

RECONCILIATION_VERSION = "landslide-forecast-reconciliation-1.0.0"

RECONCILED = "CANDIDATE_OUTCOME_RECONCILED"

PENDING = "TARGET_WINDOW_PENDING"

LATE = "FORECAST_RECORDED_AFTER_TARGET"

PRE_RECORDING_EVENT = "PRE_RECORDING_EVENT_OR_TIMING_UNCERTAINTY"

PRE_RECORDING_COVERAGE_MISSING = "PRE_RECORDING_NON_EVENT_COVERAGE_UNAVAILABLE"


def validate_ledger_entry(
    entry: dict,
) -> tuple[datetime, datetime, datetime]:
    """Verify an immutable ledger entry and its original window."""

    verify_document(
        entry,
        "ledger_entry_sha256",
    )

    window = entry["forecast_window"]

    verify_document(
        window,
        "forecast_window_sha256",
    )

    if window["forecast_window_sha256"] != entry["forecast_window_sha256"]:
        raise ValueError("Ledger forecast window checksum mismatch")

    if calculate_forecast_id(window) != entry["forecast_id"]:
        raise ValueError("Ledger forecast identity mismatch")

    if window["status"] != LANDSLIDE_AVAILABLE_STATUS:
        raise ValueError("Ledger entry does not contain an available score")

    if window.get("reasons"):
        raise ValueError("Available forecast contains blockers")

    for field in (
        "source_origin",
        "zone_id",
        "horizon_seconds",
    ):
        if entry[field] != window[field]:
            raise ValueError(f"Ledger forecast field mismatch: {field}")

    origin = parse_timestamp(entry["forecast_origin"])

    target = parse_timestamp(entry["target_at"])

    first_recorded = parse_timestamp(entry["first_recorded_at"])

    inference_as_of = parse_timestamp(entry["first_inference_as_of"])

    if parse_timestamp(window["forecast_origin"]) != origin:
        raise ValueError("Ledger forecast origin mismatch")

    if parse_timestamp(window["target_at"]) != target:
        raise ValueError("Ledger forecast target mismatch")

    horizon = validate_horizon(entry["horizon_seconds"])

    if target != origin + timedelta(seconds=horizon):
        raise ValueError("Ledger target and horizon mismatch")

    if not (origin <= inference_as_of <= first_recorded):
        raise ValueError("Invalid forecast recording chronology")

    if inference_as_of >= target:
        raise ValueError("Original inference occurred after target maturity")

    if entry["future_outcome_review_eligible"] is not (first_recorded < target):
        raise ValueError("Ledger future review eligibility mismatch")

    if entry["recorded_after_target_maturity"] is not (first_recorded >= target):
        raise ValueError("Ledger maturity status mismatch")

    if entry["full_window_prospective_at_recording"] is not (first_recorded <= origin):
        raise ValueError("Ledger prospective timing mismatch")

    if window["target_semantics"] != LANDSLIDE_TARGET_SEMANTICS:
        raise ValueError("Unsupported landslide window semantics")

    if window["window_start_inclusive"] is not True or window["window_end_inclusive"] is not False:
        raise ValueError("Invalid landslide window boundaries")

    validate_score(
        window["raw_development_score"],
        "raw_development_score",
    )

    validate_score(
        window["calibrated_development_score"],
        "calibrated_development_score",
    )

    for field in (
        "field_probability_verified",
        "automatic_warning_authorized",
        "production_approval",
    ):
        if window.get(field) is not False:
            raise ValueError(f"Unsupported forecast authorization: {field}")

    if entry.get("production_approval") is not False:
        raise ValueError("Unsupported ledger authorization")

    require_text(
        entry["first_report_sha256"],
        "first_report_sha256",
    )

    return (
        origin,
        target,
        first_recorded,
    )


def verify_catalog(
    *,
    outcome_report: dict,
    source_origin: str,
    as_of: datetime,
) -> tuple[dict, bool]:
    """Reuse the existing outcome catalog validation interface."""

    verify_document(
        outcome_report,
        "outcome_report_sha256",
    )

    if outcome_report["adapter_version"] != ADAPTER_VERSION:
        raise ValueError("Unsupported landslide outcome adapter version")

    if outcome_report.get("unknown_periods_assumed_negative") is not False:
        raise ValueError("Unknown periods cannot be assumed negative")

    return verify_outcome_catalog(
        outcome_report=outcome_report,
        source_origin=SourceOrigin(source_origin),
        as_of=as_of,
    )


def assess_pre_recording_evidence(
    *,
    zone_records: list[dict],
    origin: datetime,
    first_recorded: datetime,
    as_of: datetime,
) -> dict:
    """Check the elapsed part of a delayed forecast window."""

    if first_recorded <= origin:
        return {
            "status": "FULL_WINDOW_PROSPECTIVE",
            "coverage_required": False,
            "pre_recording_coverage_complete": None,
            "pre_recording_event_detected": False,
            "evidence_available_at": None,
            "outcome_record_ids": [],
            "outcome_record_sha256_values": [],
        }

    relevant = [
        record
        for record in zone_records
        if (
            record_available(record) <= as_of
            and intervals_overlap(
                record_start(record),
                record_end(record),
                origin,
                first_recorded,
            )
        )
    ]

    events = [record for record in relevant if record["outcome_type"] == EVENT]

    if events:
        evidence = sorted(
            events,
            key=lambda record: record["record_id"],
        )

        return {
            "status": PRE_RECORDING_EVENT,
            "coverage_required": True,
            "pre_recording_coverage_complete": False,
            "pre_recording_event_detected": True,
            "evidence_available_at": max(
                record_available(record) for record in evidence
            ).isoformat(),
            "outcome_record_ids": [record["record_id"] for record in evidence],
            "outcome_record_sha256_values": [
                record["outcome_record_sha256"] for record in evidence
            ],
        }

    non_events = [record for record in relevant if record["outcome_type"] == NO_EVENT]

    covered, used = full_non_event_coverage(
        non_events,
        window_start=origin,
        window_end=first_recorded,
    )

    evidence = sorted(
        used if covered else non_events,
        key=lambda record: record["record_id"],
    )

    return {
        "status": (
            "PRE_RECORDING_NON_EVENT_CONFIRMED" if covered else PRE_RECORDING_COVERAGE_MISSING
        ),
        "coverage_required": True,
        "pre_recording_coverage_complete": covered,
        "pre_recording_event_detected": False,
        "evidence_available_at": (
            max(record_available(record) for record in evidence).isoformat() if evidence else None
        ),
        "outcome_record_ids": [record["record_id"] for record in evidence],
        "outcome_record_sha256_values": [record["outcome_record_sha256"] for record in evidence],
    }


def build_base_result(
    *,
    entry: dict,
    outcome_report: dict,
    as_of: datetime,
) -> dict:
    """Preserve the original model and forecast provenance."""

    window = entry["forecast_window"]

    origin = parse_timestamp(entry["forecast_origin"])

    target = parse_timestamp(entry["target_at"])

    first_recorded = parse_timestamp(entry["first_recorded_at"])

    return {
        "forecast_id": entry["forecast_id"],
        "forecast_window_sha256": (entry["forecast_window_sha256"]),
        "parent_ledger_entry_sha256": (entry["ledger_entry_sha256"]),
        "parent_inference_report_sha256": (entry["first_report_sha256"]),
        "parent_outcome_report_sha256": (outcome_report["outcome_report_sha256"]),
        "outcome_catalog_id": outcome_report["catalog_id"],
        "source_origin": entry["source_origin"],
        "zone_id": entry["zone_id"],
        "snapshot_sha256": window["snapshot_sha256"],
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "horizon_seconds": entry["horizon_seconds"],
        "first_recorded_at": first_recorded.isoformat(),
        "first_inference_as_of": (entry["first_inference_as_of"]),
        "reconciled_as_of": as_of.isoformat(),
        "recording_delay_seconds": (first_recorded - origin).total_seconds(),
        "target_matured": target <= as_of,
        "group_id": window["group_id"],
        "model": window["model"],
        "artifact_sha256": window["artifact_sha256"],
        "manifest_sha256": window["manifest_sha256"],
        "calibration_sha256": window["calibration_sha256"],
        "group_evaluation_sha256": (window["group_evaluation_sha256"]),
        "target_semantics": LANDSLIDE_TARGET_SEMANTICS,
        "window_start_inclusive": True,
        "window_end_inclusive": False,
        "raw_development_score": (window["raw_development_score"]),
        "calibrated_development_score": (window["calibrated_development_score"]),
        "future_outcome_review_eligible": (entry["future_outcome_review_eligible"]),
        "full_window_prospective_at_recording": (entry["full_window_prospective_at_recording"]),
        "status": "UNRESOLVED",
        "candidate_actual_outcome": None,
        "candidate_outcome_available": False,
        "label_status": None,
        "label_available_at": None,
        "candidate_scoring_eligible": False,
        "candidate_scoring_available_at": None,
        "evaluation_timing_stratum": None,
        "raw_signed_score_error": None,
        "raw_absolute_score_error": None,
        "raw_squared_score_error": None,
        "calibrated_signed_score_error": None,
        "calibrated_absolute_score_error": None,
        "calibrated_squared_score_error": None,
        "calibration_error_improvement": None,
        "outcome_record_ids": [],
        "outcome_record_sha256_values": [],
        "incident_ids": [],
        "pre_recording_assessment": None,
        "classification_result": None,
        "classification_threshold": None,
        "reasons": [],
        "original_forecast_modified": False,
        "independent_outcome_verification_completed": False,
        "field_probability_verified": False,
        "decision_threshold_validated": False,
        "automatic_learning_authorized": False,
        "training_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def finish_result(
    result: dict,
) -> dict:
    """Seal a reconciliation row without altering its source."""

    result["reconciliation_row_sha256"] = canonical_sha256(result)

    return result


def reconcile_landslide_forecast(
    *,
    entry: dict,
    outcome_report: dict,
    zone_records: list[dict],
    eligible_catalog: bool,
    as_of: datetime,
) -> dict:
    """Reconcile an original event-window score with candidate evidence."""

    as_of = utc_datetime(as_of)

    origin, target, first_recorded = validate_ledger_entry(entry)

    if first_recorded > as_of:
        raise ValueError("Forecast was not recorded at reconciliation cutoff")

    result = build_base_result(
        entry=entry,
        outcome_report=outcome_report,
        as_of=as_of,
    )

    if target > as_of:
        result["status"] = PENDING

        result["reasons"] = ["FORECAST_TARGET_NOT_MATURED"]

        return finish_result(result)

    alignment = align_outcome_window(
        zone_records=zone_records,
        window_start=origin,
        window_end=target,
        as_of=as_of,
        eligible_catalog=eligible_catalog,
    )

    label = alignment["candidate_label"]

    if label is not None:
        if type(label) is not int or label not in (0, 1):
            raise ValueError("Invalid aligned candidate outcome")

    result.update(
        {
            "label_status": alignment["label_status"],
            "candidate_actual_outcome": label,
            "candidate_outcome_available": (label is not None),
            "label_available_at": (alignment["label_available_at"]),
            "outcome_record_ids": (alignment["outcome_record_ids"]),
            "outcome_record_sha256_values": (alignment["outcome_record_sha256_values"]),
            "incident_ids": alignment["incident_ids"],
        }
    )

    if first_recorded >= target:
        result["status"] = LATE

        result["reasons"] = ["FORECAST_NOT_RECORDED_BEFORE_TARGET"]

        return finish_result(result)

    if label is None:
        result["status"] = alignment["label_status"]

        result["reasons"] = [alignment["label_status"]]

        return finish_result(result)

    if alignment["label_available_at"] is None:
        raise ValueError("Candidate outcome has no availability timestamp")

    label_available_at = parse_timestamp(alignment["label_available_at"])

    if label_available_at > as_of:
        raise ValueError("Candidate outcome is unavailable at cutoff")

    pre_recording = assess_pre_recording_evidence(
        zone_records=zone_records,
        origin=origin,
        first_recorded=first_recorded,
        as_of=as_of,
    )

    result["pre_recording_assessment"] = pre_recording

    if pre_recording["pre_recording_event_detected"]:
        result["status"] = PRE_RECORDING_EVENT

        result["reasons"] = [PRE_RECORDING_EVENT]

        return finish_result(result)

    if pre_recording["coverage_required"] and not pre_recording["pre_recording_coverage_complete"]:
        result["status"] = PRE_RECORDING_COVERAGE_MISSING

        result["reasons"] = [PRE_RECORDING_COVERAGE_MISSING]

        return finish_result(result)

    raw = validate_score(
        result["raw_development_score"],
        "raw_development_score",
    )

    calibrated = validate_score(
        result["calibrated_development_score"],
        "calibrated_development_score",
    )

    raw_error = raw - label

    calibrated_error = calibrated - label

    raw_squared = raw_error**2

    calibrated_squared = calibrated_error**2

    scoring_availability = [
        target,
        first_recorded,
        label_available_at,
        parse_timestamp(outcome_report["imported_as_of"]),
    ]

    if pre_recording["evidence_available_at"] is not None:
        scoring_availability.append(parse_timestamp(pre_recording["evidence_available_at"]))

    result.update(
        {
            "status": RECONCILED,
            "candidate_scoring_eligible": True,
            "candidate_scoring_available_at": max(scoring_availability).isoformat(),
            "evaluation_timing_stratum": (
                "FULL_WINDOW_PROSPECTIVE"
                if first_recorded <= origin
                else ("DELAYED_RECORDING_WITH_DOCUMENTED_PRE_RECORDING_NON_EVENT_COVERAGE")
            ),
            "raw_signed_score_error": raw_error,
            "raw_absolute_score_error": abs(raw_error),
            "raw_squared_score_error": raw_squared,
            "calibrated_signed_score_error": (calibrated_error),
            "calibrated_absolute_score_error": abs(calibrated_error),
            "calibrated_squared_score_error": (calibrated_squared),
            "calibration_error_improvement": (raw_squared - calibrated_squared),
            "reasons": [],
        }
    )

    return finish_result(result)


def mean_or_none(
    rows: list[dict],
    field: str,
) -> float | None:
    """Calculate a mean without treating missing errors as zero."""

    if not rows:
        return None

    return fsum(row[field] for row in rows) / len(rows)


def build_candidate_metrics(
    rows: list[dict],
) -> dict:
    """Summarize candidate score errors without field-risk claims."""

    scored = [row for row in rows if row["candidate_scoring_eligible"]]

    return {
        "scored_forecast_count": len(scored),
        "positive_candidate_outcome_count": sum(
            row["candidate_actual_outcome"] == 1 for row in scored
        ),
        "negative_candidate_outcome_count": sum(
            row["candidate_actual_outcome"] == 0 for row in scored
        ),
        "raw_mean_absolute_score_error": (
            mean_or_none(
                scored,
                "raw_absolute_score_error",
            )
        ),
        "calibrated_mean_absolute_score_error": (
            mean_or_none(
                scored,
                "calibrated_absolute_score_error",
            )
        ),
        "raw_candidate_brier_score": (
            mean_or_none(
                scored,
                "raw_squared_score_error",
            )
        ),
        "calibrated_candidate_brier_score": (
            mean_or_none(
                scored,
                "calibrated_squared_score_error",
            )
        ),
        "mean_calibration_error_improvement": (
            mean_or_none(
                scored,
                "calibration_error_improvement",
            )
        ),
        "classification_threshold_applied": False,
        "independent_outcome_verification_completed": False,
        "overlapping_forecast_dependence_adjusted": False,
        "field_performance_verified": False,
    }


def build_landslide_reconciliation(
    *,
    ledger_entries: list[dict],
    outcome_report: dict,
    source_origin: str,
    as_of: datetime,
) -> dict:
    """Build a deterministic point-in-time reconciliation report."""

    as_of = utc_datetime(as_of)

    source_origin = SourceOrigin(source_origin).value

    grouped, eligible_catalog = verify_catalog(
        outcome_report=outcome_report,
        source_origin=source_origin,
        as_of=as_of,
    )

    seen = set()

    eligible_entries = []

    excluded_future_recording_count = 0

    for entry in ledger_entries:
        validate_ledger_entry(entry)

        if entry["source_origin"] != source_origin:
            raise ValueError("Ledger reconciliation source mismatch")

        forecast_id = entry["forecast_id"]

        if forecast_id in seen:
            raise ValueError("Duplicate ledger forecast identity")

        seen.add(forecast_id)

        first_recorded = parse_timestamp(entry["first_recorded_at"])

        if first_recorded > as_of:
            excluded_future_recording_count += 1

            continue

        eligible_entries.append(entry)

    rows = [
        reconcile_landslide_forecast(
            entry=entry,
            outcome_report=outcome_report,
            zone_records=grouped.get(
                entry["zone_id"],
                [],
            ),
            eligible_catalog=eligible_catalog,
            as_of=as_of,
        )
        for entry in sorted(
            eligible_entries,
            key=lambda item: (
                item["zone_id"],
                parse_timestamp(item["target_at"]),
                item["forecast_id"],
            ),
        )
    ]

    counts = Counter(row["status"] for row in rows)

    matured = [row for row in rows if row["target_matured"]]

    matured_reviewable = [row for row in matured if row["future_outcome_review_eligible"]]

    candidate_outcomes = [row for row in rows if row["candidate_outcome_available"]]

    scored = [row for row in rows if row["candidate_scoring_eligible"]]

    full_window_rows = [
        row for row in scored if row["evaluation_timing_stratum"] == "FULL_WINDOW_PROSPECTIVE"
    ]

    delayed_rows = [
        row
        for row in scored
        if row["evaluation_timing_stratum"]
        == ("DELAYED_RECORDING_WITH_DOCUMENTED_PRE_RECORDING_NON_EVENT_COVERAGE")
    ]

    if not rows:
        status = "NO_FORECASTS_TO_RECONCILE"

    elif not matured:
        status = "AWAITING_FORECAST_MATURITY"

    elif not scored:
        status = "NO_SCORABLE_CANDIDATE_OUTCOMES"

    elif len(scored) != len(rows):
        status = "PARTIAL_CANDIDATE_RECONCILIATION"

    else:
        status = "CANDIDATE_RECONCILIATION_COMPLETED"

    report = {
        "reconciliation_version": (RECONCILIATION_VERSION),
        "status": status,
        "source_origin": source_origin,
        "reconciled_as_of": as_of.isoformat(),
        "parent_outcome_report_sha256": (outcome_report["outcome_report_sha256"]),
        "outcome_catalog_id": (outcome_report["catalog_id"]),
        "outcome_catalog_status": (outcome_report["status"]),
        "outcome_catalog_eligible": eligible_catalog,
        "outcome_catalog_independent_verification_completed": (False),
        "outcome_catalog_imported_as_of": (outcome_report["imported_as_of"]),
        "outcome_record_count": (outcome_report["accepted_record_count"]),
        "input_ledger_forecast_count": len(ledger_entries),
        "excluded_future_recording_count": (excluded_future_recording_count),
        "processed_forecast_count": len(rows),
        "matured_forecast_count": len(matured),
        "matured_reviewable_forecast_count": len(matured_reviewable),
        "pending_forecast_count": counts[PENDING],
        "late_forecast_count": counts[LATE],
        "pre_recording_event_count": counts[PRE_RECORDING_EVENT],
        "pre_recording_coverage_missing_count": counts[PRE_RECORDING_COVERAGE_MISSING],
        "candidate_outcome_count": len(candidate_outcomes),
        "candidate_positive_outcome_count": sum(
            row["candidate_actual_outcome"] == 1 for row in candidate_outcomes
        ),
        "candidate_negative_outcome_count": sum(
            row["candidate_actual_outcome"] == 0 for row in candidate_outcomes
        ),
        "scored_candidate_forecast_count": len(scored),
        "unscored_forecast_count": (len(rows) - len(scored)),
        "full_window_scored_count": len(full_window_rows),
        "delayed_recording_scored_count": len(delayed_rows),
        "candidate_scoring_coverage": (
            len(scored) / len(matured_reviewable) if matured_reviewable else None
        ),
        "status_counts": dict(sorted(counts.items())),
        "candidate_metrics": build_candidate_metrics(rows),
        "timing_stratum_metrics": {
            "full_window_prospective": (build_candidate_metrics(full_window_rows)),
            "delayed_recording_with_pre_recording_coverage": (
                build_candidate_metrics(delayed_rows)
            ),
        },
        "ledger_entry_sha256_values": sorted(
            entry["ledger_entry_sha256"] for entry in eligible_entries
        ),
        "rows": rows,
        "target_alignment_policy": (LANDSLIDE_TARGET_SEMANTICS),
        "unknown_outcomes_assumed_negative": False,
        "missing_coverage_assumed_complete": False,
        "original_forecasts_modified": False,
        "outcome_records_modified": False,
        "candidate_metrics_are_field_accuracy": False,
        "decision_threshold_validated": False,
        "automatic_learning_performed": False,
        "automatic_retraining_authorized": False,
        "models_retrained": False,
        "field_probability_verified": False,
        "risk_classification_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["reconciliation_report_sha256"] = canonical_sha256(report)

    return report


def write_reconciliation_report(
    *,
    report: dict,
    output_path: str | Path,
) -> Path:
    """Persist a new report without overwriting previous evidence."""

    path = Path(output_path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open(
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

    return path


def main() -> None:
    """Run reconciliation against a stored outcome catalog."""

    parser = argparse.ArgumentParser(
        description=("Reconcile C3 landslide forecasts with documented outcome evidence.")
    )

    parser.add_argument(
        "--ledger",
        default=str(DEFAULT_LEDGER_PATH),
    )

    parser.add_argument(
        "--outcome-report",
        required=True,
    )

    parser.add_argument(
        "--source-origin",
        required=True,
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

    as_of = parse_timestamp(arguments.as_of) if arguments.as_of is not None else datetime.now(UTC)

    source_origin = SourceOrigin(arguments.source_origin).value

    outcome_report = json.loads(Path(arguments.outcome_report).read_text(encoding="utf-8-sig"))

    if not isinstance(outcome_report, dict):
        raise ValueError("Outcome report must be a JSON object")

    entries = load_ledger_forecasts(
        ledger_path=arguments.ledger,
        source_origin=source_origin,
    )

    report = build_landslide_reconciliation(
        ledger_entries=entries,
        outcome_report=outcome_report,
        source_origin=source_origin,
        as_of=as_of,
    )

    output = write_reconciliation_report(
        report=report,
        output_path=arguments.output,
    )

    summary = {
        key: value
        for key, value in report.items()
        if key
        not in (
            "rows",
            "ledger_entry_sha256_values",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(f"Landslide reconciliation report: {output}")


if __name__ == "__main__":
    main()
