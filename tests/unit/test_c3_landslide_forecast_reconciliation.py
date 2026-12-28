"""Tests for landslide forecast reconciliation and candidate scoring."""

from copy import deepcopy
from datetime import timedelta

import pytest
from test_c3_landslide_outcome_adapter import (
    event_row,
    make_config,
    non_event_row,
    write_csv,
)
from test_c3_unified_forecast_timeline import (
    make_environmental_report,
    make_landslide_report,
    make_landslide_window,
)

from components.c3_forecasting.landslide_forecast_ledger import (
    load_ledger_forecasts,
    record_inference_report,
)
from components.c3_forecasting.landslide_forecast_reconciliation import (
    LATE,
    PENDING,
    PRE_RECORDING_COVERAGE_MISSING,
    PRE_RECORDING_EVENT,
    RECONCILED,
    build_candidate_metrics,
    build_landslide_reconciliation,
    write_reconciliation_report,
)
from components.c3_forecasting.landslide_outcome_adapter import (
    build_landslide_outcome_report,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

HORIZON = 3600


def seal(
    document,
    checksum_field,
):
    document.pop(
        checksum_field,
        None,
    )

    document[checksum_field] = canonical_sha256(document)

    return document


def make_case(
    tmp_path,
    *,
    recording_delay_seconds=10,
    horizon_seconds=HORIZON,
):
    """Create and record a controlled landslide development forecast."""

    environmental = make_environmental_report()

    window = make_landslide_window(
        environmental,
        horizon_seconds=horizon_seconds,
    )

    inference = make_landslide_report(
        environmental,
        [window],
    )

    origin = parse_timestamp(window["forecast_origin"])

    target = parse_timestamp(window["target_at"])

    recorded = origin + timedelta(seconds=recording_delay_seconds)

    ledger_path = tmp_path / "forecasts.sqlite3"

    record_inference_report(
        ledger_path=ledger_path,
        report=inference,
        recorded_at=recorded,
    )

    entries = load_ledger_forecasts(
        ledger_path=ledger_path,
    )

    return {
        "entries": entries,
        "inference": inference,
        "origin": origin,
        "target": target,
        "recorded": recorded,
        "zone_id": window["zone_id"],
        "source_origin": window["source_origin"],
        "as_of": target + timedelta(days=1),
    }


def make_catalog(
    tmp_path,
    case,
    rows,
    *,
    as_of=None,
    source_origin=None,
    zone_id=None,
):
    """Create an actual checksummed outcome adapter report."""

    cutoff = case["as_of"] if as_of is None else as_of

    target_source = case["source_origin"] if source_origin is None else source_origin

    mapped_zone = case["zone_id"] if zone_id is None else zone_id

    config = make_config(
        target_source_origin=target_source,
        zone_mapping={
            "EXTERNAL-01": {
                "zone_id": mapped_zone,
                "mapping_reference": "TEST-ZONE-MAPPING",
            }
        },
    )

    path = (
        write_csv(
            tmp_path,
            rows,
        )
        if rows
        else None
    )

    return build_landslide_outcome_report(
        config=config,
        csv_path=path,
        as_of=cutoff,
    )


def event(
    case,
    *,
    start_seconds=120,
    end_seconds=180,
    record_id="EVENT-001",
    incident_id="INCIDENT-001",
):
    """Build controlled incident evidence relative to the forecast."""

    start = case["origin"] + timedelta(seconds=start_seconds)

    end = case["origin"] + timedelta(seconds=end_seconds)

    available = end + timedelta(seconds=2)

    return event_row(
        record_id=record_id,
        incident_id=incident_id,
        start_at=start.isoformat(),
        end_at=end.isoformat(),
        verified_at=(end + timedelta(seconds=1)).isoformat(),
        available_at=available.isoformat(),
    )


def coverage(
    case,
    *,
    start_seconds=0,
    end_seconds=None,
    record_id="COVERAGE-001",
):
    """Build explicit zone-wide non-event coverage evidence."""

    start = case["origin"] + timedelta(seconds=start_seconds)

    end = case["target"] if end_seconds is None else case["origin"] + timedelta(seconds=end_seconds)

    return non_event_row(
        record_id=record_id,
        start_at=start.isoformat(),
        end_at=end.isoformat(),
        verified_at=(end + timedelta(seconds=1)).isoformat(),
        available_at=(end + timedelta(seconds=2)).isoformat(),
    )


def execute(
    case,
    catalog,
    *,
    as_of=None,
    entries=None,
):
    """Execute deterministic candidate reconciliation."""

    return build_landslide_reconciliation(
        ledger_entries=(case["entries"] if entries is None else entries),
        outcome_report=catalog,
        source_origin=case["source_origin"],
        as_of=(case["as_of"] if as_of is None else as_of),
    )


def first_row(
    report,
):
    return report["rows"][0]


def positive_catalog(
    tmp_path,
    case,
):
    """Provide an event and non-event coverage before recording."""

    recording_delay = int((case["recorded"] - case["origin"]).total_seconds())

    rows = [event(case)]

    if recording_delay > 0:
        rows.append(
            coverage(
                case,
                end_seconds=recording_delay,
            )
        )

    return make_catalog(
        tmp_path,
        case,
        rows,
    )


def test_no_forecasts_to_reconcile(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [],
    )

    report = execute(
        case,
        catalog,
        entries=[],
    )

    assert report["status"] == ("NO_FORECASTS_TO_RECONCILE")

    assert report["processed_forecast_count"] == 0

    assert report["scored_candidate_forecast_count"] == 0

    assert report["rows"] == []


def test_positive_outcome_reconciled(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    report = execute(
        case,
        catalog,
    )

    row = first_row(report)

    assert row["status"] == RECONCILED

    assert row["candidate_actual_outcome"] == 1

    assert row["candidate_scoring_eligible"] is True

    assert row["incident_ids"] == ["INCIDENT-001"]


def test_negative_outcome_reconciled(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [coverage(case)],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == RECONCILED

    assert row["candidate_actual_outcome"] == 0

    assert row["candidate_scoring_eligible"] is True


def test_raw_signed_error(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    assert row["raw_signed_score_error"] == pytest.approx(row["raw_development_score"] - 1.0)


def test_calibrated_absolute_score_error(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    assert row["calibrated_absolute_score_error"] == pytest.approx(
        abs(row["calibrated_development_score"] - 1.0)
    )


def test_raw_squared_score_error(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    expected = (row["raw_development_score"] - 1.0) ** 2

    assert row["raw_squared_score_error"] == pytest.approx(expected)


def test_candidate_brier_score(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [coverage(case)],
    )

    report = execute(
        case,
        catalog,
    )

    row = first_row(report)

    assert report["candidate_metrics"]["calibrated_candidate_brier_score"] == pytest.approx(
        row["calibrated_development_score"] ** 2
    )


def test_calibration_error_improvement(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    expected = row["raw_squared_score_error"] - row["calibrated_squared_score_error"]

    assert row["calibration_error_improvement"] == pytest.approx(expected)


def test_pending_target_window(tmp_path):
    case = make_case(tmp_path)

    as_of = case["origin"] + timedelta(seconds=30)

    catalog = make_catalog(
        tmp_path,
        case,
        [],
        as_of=as_of,
    )

    report = execute(
        case,
        catalog,
        as_of=as_of,
    )

    row = first_row(report)

    assert report["status"] == ("AWAITING_FORECAST_MATURITY")

    assert row["status"] == PENDING

    assert row["target_matured"] is False

    assert row["candidate_actual_outcome"] is None

    assert row["candidate_scoring_eligible"] is False


def test_missing_catalog_not_negative(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [],
    )

    row = first_row(execute(case, catalog))

    assert row["candidate_actual_outcome"] is None

    assert row["candidate_scoring_eligible"] is False

    assert row["status"] == ("OUTCOME_CATALOG_UNAVAILABLE_OR_REQUIRES_REVIEW")


def test_unknown_outcome_not_negative(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            event(
                case,
                start_seconds=HORIZON + 60,
                end_seconds=HORIZON + 120,
            )
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == "OUTCOME_UNKNOWN"

    assert row["candidate_actual_outcome"] is None


def test_incomplete_non_event_coverage(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            coverage(
                case,
                end_seconds=HORIZON // 2,
            )
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == ("INCOMPLETE_NON_EVENT_COVERAGE")

    assert row["candidate_actual_outcome"] is None

    assert row["candidate_scoring_eligible"] is False


def test_adjacent_coverage_intervals(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            coverage(
                case,
                start_seconds=0,
                end_seconds=1800,
                record_id="COVERAGE-A",
            ),
            coverage(
                case,
                start_seconds=1800,
                end_seconds=3600,
                record_id="COVERAGE-B",
            ),
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == RECONCILED

    assert row["candidate_actual_outcome"] == 0

    assert len(row["outcome_record_ids"]) == 2


def test_conflicting_event_and_non_event(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            event(case),
            coverage(case),
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == ("CONFLICTING_EVENT_AND_NON_EVENT_EVIDENCE")

    assert row["candidate_actual_outcome"] is None

    assert row["candidate_scoring_eligible"] is False


def test_event_boundary_uncertainty(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            event(
                case,
                start_seconds=-5,
                end_seconds=20,
            )
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == ("EVENT_TIME_BOUNDARY_UNCERTAIN")

    assert row["candidate_actual_outcome"] is None


def test_event_at_exclusive_target_boundary(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            event(
                case,
                start_seconds=HORIZON,
                end_seconds=HORIZON + 60,
            ),
            coverage(case),
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == RECONCILED

    assert row["candidate_actual_outcome"] == 0


def test_late_recorded_forecast_not_scored(tmp_path):
    case = make_case(
        tmp_path,
        recording_delay_seconds=HORIZON + 1,
    )

    catalog = make_catalog(
        tmp_path,
        case,
        [event(case)],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == LATE

    assert row["candidate_actual_outcome"] == 1

    assert row["candidate_scoring_eligible"] is False

    assert row["calibrated_squared_score_error"] is None


def test_event_before_recording_not_scored(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            event(
                case,
                start_seconds=2,
                end_seconds=5,
            )
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == PRE_RECORDING_EVENT

    assert row["candidate_actual_outcome"] == 1

    assert row["candidate_scoring_eligible"] is False


def test_event_overlapping_recording_time(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            event(
                case,
                start_seconds=5,
                end_seconds=20,
            )
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == PRE_RECORDING_EVENT

    assert row["candidate_scoring_eligible"] is False


def test_missing_pre_recording_coverage(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [event(case)],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == (PRE_RECORDING_COVERAGE_MISSING)

    assert row["candidate_actual_outcome"] == 1

    assert row["candidate_scoring_eligible"] is False


def test_partial_pre_recording_coverage(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [
            event(case),
            coverage(
                case,
                end_seconds=5,
            ),
        ],
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == (PRE_RECORDING_COVERAGE_MISSING)

    assert row["candidate_scoring_eligible"] is False


def test_delayed_recording_with_coverage(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == RECONCILED

    assert row["evaluation_timing_stratum"] == (
        "DELAYED_RECORDING_WITH_DOCUMENTED_PRE_RECORDING_NON_EVENT_COVERAGE"
    )

    assert row["pre_recording_assessment"]["pre_recording_coverage_complete"] is True


def test_full_window_prospective(tmp_path):
    case = make_case(
        tmp_path,
        recording_delay_seconds=0,
    )

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == RECONCILED

    assert row["evaluation_timing_stratum"] == ("FULL_WINDOW_PROSPECTIVE")

    assert row["pre_recording_assessment"]["coverage_required"] is False


def test_timing_strata_separated(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    report = execute(
        case,
        catalog,
    )

    assert report["full_window_scored_count"] == 0

    assert report["delayed_recording_scored_count"] == 1

    assert report["timing_stratum_metrics"]["full_window_prospective"]["scored_forecast_count"] == 0


def test_wrong_zone_not_matched(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [event(case)],
        zone_id="OTHER-ZONE",
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == "OUTCOME_UNKNOWN"

    assert row["candidate_actual_outcome"] is None


def test_outcome_source_mismatch(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [event(case)],
        source_origin="SIMULATED",
    )

    with pytest.raises(
        ValueError,
        match="source",
    ):
        execute(
            case,
            catalog,
        )


def test_future_catalog_cutoff_rejected(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    earlier_cutoff = case["as_of"] - timedelta(seconds=1)

    with pytest.raises(
        ValueError,
        match="postdates",
    ):
        execute(
            case,
            catalog,
            as_of=earlier_cutoff,
        )


def test_future_ledger_recording_excluded(tmp_path):
    case = make_case(tmp_path)

    as_of = case["origin"] + timedelta(seconds=1)

    catalog = make_catalog(
        tmp_path,
        case,
        [],
        as_of=as_of,
    )

    report = execute(
        case,
        catalog,
        as_of=as_of,
    )

    assert report["excluded_future_recording_count"] == 1

    assert report["rows"] == []


def test_duplicate_forecast_rejected(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    entries = [
        case["entries"][0],
        deepcopy(case["entries"][0]),
    ]

    with pytest.raises(
        ValueError,
        match="Duplicate ledger forecast",
    ):
        execute(
            case,
            catalog,
            entries=entries,
        )


def test_modified_ledger_entry_rejected(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    entry = deepcopy(case["entries"][0])

    entry["zone_id"] = "MODIFIED-ZONE"

    with pytest.raises(ValueError):
        execute(
            case,
            catalog,
            entries=[entry],
        )


def test_modified_nested_forecast_rejected(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    entry = deepcopy(case["entries"][0])

    entry["forecast_window"]["calibrated_development_score"] = 0.99

    seal(
        entry,
        "ledger_entry_sha256",
    )

    with pytest.raises(ValueError):
        execute(
            case,
            catalog,
            entries=[entry],
        )


def test_modified_catalog_rejected(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    catalog["catalog_id"] = "MODIFIED-CATALOG"

    with pytest.raises(ValueError):
        execute(
            case,
            catalog,
        )


def test_modified_catalog_record_rejected(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    catalog["records"][0]["zone_id"] = "MODIFIED-ZONE"

    seal(
        catalog,
        "outcome_report_sha256",
    )

    with pytest.raises(ValueError):
        execute(
            case,
            catalog,
        )


def test_catalog_with_issues_requires_review(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    catalog["status"] = "OUTCOME_RECORDS_REQUIRE_REVIEW"

    catalog["issue_count"] = 1

    seal(
        catalog,
        "outcome_report_sha256",
    )

    row = first_row(execute(case, catalog))

    assert row["status"] == ("OUTCOME_CATALOG_UNAVAILABLE_OR_REQUIRES_REVIEW")

    assert row["candidate_scoring_eligible"] is False


def test_no_metrics_without_scored_outcomes(tmp_path):
    case = make_case(tmp_path)

    catalog = make_catalog(
        tmp_path,
        case,
        [],
    )

    report = execute(
        case,
        catalog,
    )

    metrics = report["candidate_metrics"]

    assert metrics["scored_forecast_count"] == 0

    assert metrics["raw_candidate_brier_score"] is None

    assert metrics["calibrated_candidate_brier_score"] is None


def test_candidate_metric_aggregation():
    metrics = build_candidate_metrics(
        [
            {
                "candidate_scoring_eligible": True,
                "candidate_actual_outcome": 1,
                "raw_absolute_score_error": 0.2,
                "raw_squared_score_error": 0.04,
                "calibrated_absolute_score_error": 0.3,
                "calibrated_squared_score_error": 0.09,
                "calibration_error_improvement": -0.05,
            },
            {
                "candidate_scoring_eligible": True,
                "candidate_actual_outcome": 0,
                "raw_absolute_score_error": 0.4,
                "raw_squared_score_error": 0.16,
                "calibrated_absolute_score_error": 0.2,
                "calibrated_squared_score_error": 0.04,
                "calibration_error_improvement": 0.12,
            },
            {
                "candidate_scoring_eligible": False,
                "candidate_actual_outcome": None,
            },
        ]
    )

    assert metrics["scored_forecast_count"] == 2

    assert metrics["positive_candidate_outcome_count"] == 1

    assert metrics["negative_candidate_outcome_count"] == 1

    assert metrics["raw_candidate_brier_score"] == pytest.approx(0.10)

    assert metrics["calibrated_candidate_brier_score"] == pytest.approx(0.065)


def test_candidate_scoring_coverage(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    report = execute(
        case,
        catalog,
    )

    assert report["candidate_scoring_coverage"] == 1.0


def test_outcome_availability_preserved(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    available = parse_timestamp(row["candidate_scoring_available_at"])

    label_available = parse_timestamp(row["label_available_at"])

    assert available >= case["target"]

    assert available >= label_available

    assert available <= case["as_of"]


def test_forecast_provenance_preserved(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    original = case["entries"][0]

    assert row["forecast_id"] == (original["forecast_id"])

    assert row["parent_ledger_entry_sha256"] == (original["ledger_entry_sha256"])

    assert row["artifact_sha256"] == (original["forecast_window"]["artifact_sha256"])

    assert row["parent_outcome_report_sha256"] == (catalog["outcome_report_sha256"])


def test_dynamic_longer_horizon(tmp_path):
    horizon = 30 * 86400

    case = make_case(
        tmp_path,
        horizon_seconds=horizon,
    )

    catalog = make_catalog(
        tmp_path,
        case,
        [coverage(case)],
    )

    row = first_row(execute(case, catalog))

    assert row["horizon_seconds"] == horizon

    assert row["status"] == RECONCILED

    assert row["candidate_actual_outcome"] == 0


def test_original_inputs_preserved(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    old_entries = deepcopy(case["entries"])

    old_catalog = deepcopy(catalog)

    execute(
        case,
        catalog,
    )

    assert case["entries"] == old_entries

    assert catalog == old_catalog


def test_deterministic_reconciliation(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    first = execute(
        case,
        catalog,
    )

    second = execute(
        case,
        deepcopy(catalog),
    )

    assert first == second


def test_row_checksum(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = deepcopy(first_row(execute(case, catalog)))

    checksum = row.pop("reconciliation_row_sha256")

    assert checksum == canonical_sha256(row)


def test_report_checksum(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    report = execute(
        case,
        catalog,
    )

    checksum = report.pop("reconciliation_report_sha256")

    assert checksum == canonical_sha256(report)


def test_no_classification_threshold_applied(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    row = first_row(execute(case, catalog))

    assert row["classification_result"] is None

    assert row["classification_threshold"] is None

    assert row["decision_threshold_validated"] is False


def test_no_production_authorization(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    report = execute(
        case,
        catalog,
    )

    row = first_row(report)

    assert report["automatic_retraining_authorized"] is False

    assert report["production_approval"] is False

    assert report["automatic_warning_authorized"] is False

    assert row["training_authorized"] is False

    assert row["field_probability_verified"] is False

    assert row["independent_outcome_verification_completed"] is False


def test_report_persistence(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    report = execute(
        case,
        catalog,
    )

    output = tmp_path / "reconciliation.json"

    saved = write_reconciliation_report(
        report=report,
        output_path=output,
    )

    assert saved == output

    assert output.is_file()


def test_previous_report_not_overwritten(tmp_path):
    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    report = execute(
        case,
        catalog,
    )

    output = tmp_path / "reconciliation.json"

    write_reconciliation_report(
        report=report,
        output_path=output,
    )

    with pytest.raises(FileExistsError):
        write_reconciliation_report(
            report=report,
            output_path=output,
        )
