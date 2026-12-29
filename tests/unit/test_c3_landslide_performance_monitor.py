"""Tests for C3 landslide candidate performance monitoring."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from test_c3_landslide_forecast_reconciliation import (
    coverage,
    execute,
    make_case,
    make_catalog,
    positive_catalog,
    seal,
)

from components.c3_forecasting.landslide_forecast_ledger import (
    calculate_forecast_id,
)
from components.c3_forecasting.landslide_performance_monitor import (
    INSUFFICIENT,
    REVIEW_REQUIRED,
    WITHIN_POLICY,
    LandslidePerformancePolicy,
    build_landslide_performance_report,
    group_identity,
    load_landslide_performance_policy,
    select_nonoverlapping_windows,
    summarize_monitoring_group,
)
from components.c3_forecasting.operational_forecast_timeline import (
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


def make_report(
    tmp_path,
):
    """Build a real controlled ledger-to-reconciliation report."""

    case = make_case(tmp_path)

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    return (
        case,
        execute(case, catalog),
    )


def monitor(
    case,
    reports,
    *,
    policy=None,
    as_of=None,
):
    """Execute deterministic candidate performance monitoring."""

    return build_landslide_performance_report(
        reconciliation_reports=reports,
        source_origin=case["source_origin"],
        as_of=(case["as_of"] if as_of is None else as_of),
        policy=policy,
    )


def reseal_report(
    report,
):
    """Update nested and parent checksums after fixture changes."""

    for row in report["rows"]:
        seal(
            row,
            "reconciliation_row_sha256",
        )

    return seal(
        report,
        "reconciliation_report_sha256",
    )


def revise_cutoff(
    report,
    new_cutoff,
):
    """Create a later reconciliation revision for testing."""

    result = deepcopy(report)

    result["reconciled_as_of"] = new_cutoff.isoformat()

    for row in result["rows"]:
        row["reconciled_as_of"] = new_cutoff.isoformat()

    return reseal_report(result)


def first_group(
    report,
):
    return report["groups"][0]


def simple_window(
    forecast_id,
    start_seconds,
    end_seconds,
    **overrides,
):
    """Create an isolated window-selection test fixture."""

    origin = datetime(
        2026,
        1,
        1,
        tzinfo=UTC,
    )

    window = {
        "forecast_id": forecast_id,
        "forecast_origin": (origin + timedelta(seconds=start_seconds)).isoformat(),
        "target_at": (origin + timedelta(seconds=end_seconds)).isoformat(),
    }

    window.update(overrides)

    return window


def make_review_policy(
    **overrides,
):
    """Reduced evidence settings for controlled testing only."""

    values = {
        "minimum_scored_examples": 2,
        "minimum_positive_examples": 1,
        "minimum_negative_examples": 1,
        "minimum_unique_incidents": 1,
        "minimum_unique_outcome_records": 1,
        "minimum_scoring_coverage": 1.0,
        "maximum_candidate_brier_score": 0.5,
        "maximum_calibration_degradation": 0.5,
    }

    values.update(overrides)

    return LandslidePerformancePolicy.model_validate(values)


def make_scored_pair(
    tmp_path,
):
    """Build two synthetic independent-window screening fixtures."""

    case, positive = make_report(tmp_path)

    negative_catalog = make_catalog(
        tmp_path,
        case,
        [coverage(case)],
    )

    negative = execute(
        case,
        negative_catalog,
    )

    positive_row = deepcopy(positive["rows"][0])

    negative_row = deepcopy(negative["rows"][0])

    # Shift the controlled negative window backwards so the
    # two test forecast windows do not overlap.
    #
    # This fixture tests group aggregation only.
    # It is not an additional genuine ledger observation.

    for field in (
        "forecast_origin",
        "target_at",
        "first_recorded_at",
        "first_inference_as_of",
    ):
        negative_row[field] = (
            parse_timestamp(negative_row[field]) - timedelta(hours=2)
        ).isoformat()

    negative_row["forecast_id"] = calculate_forecast_id(negative_row)

    seal(
        negative_row,
        "reconciliation_row_sha256",
    )

    return [
        positive_row,
        negative_row,
    ]


def summarize(
    rows,
    *,
    policy=None,
):
    """Evaluate an isolated monitoring group."""

    return summarize_monitoring_group(
        identity=group_identity(rows[0]),
        rows=rows,
        policy=(make_review_policy() if policy is None else policy),
    )


def test_default_policy():
    policy = load_landslide_performance_policy()

    assert policy.minimum_scored_examples == 30

    assert policy.minimum_positive_examples == 5

    assert policy.minimum_negative_examples == 5

    assert policy.minimum_unique_incidents == 5

    assert policy.minimum_scoring_coverage == 0.90


@pytest.mark.parametrize(
    "overrides",
    [
        {"minimum_scored_examples": 0},
        {"minimum_unique_incidents": -1},
        {"minimum_scoring_coverage": 1.1},
        {"maximum_candidate_brier_score": -0.1},
        {"maximum_calibration_degradation": float("nan")},
    ],
)
def test_invalid_policy(overrides):
    with pytest.raises(ValidationError):
        LandslidePerformancePolicy.model_validate(overrides)


def test_empty_monitoring_report(tmp_path):
    case, report = make_report(tmp_path)

    result = monitor(
        case,
        [],
    )

    assert report["rows"]

    assert result["status"] == ("NO_FORECASTS_TO_MONITOR")

    assert result["total_monitoring_group_count"] == 0


def test_insufficient_candidate_evidence(tmp_path):
    case, report = make_report(tmp_path)

    result = monitor(
        case,
        [report],
    )

    group = first_group(result)

    assert result["status"] == INSUFFICIENT

    assert group["status"] == INSUFFICIENT

    assert group["scored_forecast_count"] == 1

    assert "INSUFFICIENT_SCORED_EXAMPLES" in (group["insufficient_evidence_reasons"])


def test_duplicate_report_not_counted(tmp_path):
    case, report = make_report(tmp_path)

    result = monitor(
        case,
        [
            report,
            deepcopy(report),
        ],
    )

    assert result["duplicate_report_count"] == 1

    assert result["unique_eligible_report_count"] == 1

    assert result["unique_forecast_count"] == 1


def test_repeated_revision_not_counted_twice(tmp_path):
    case, report = make_report(tmp_path)

    later = case["as_of"] + timedelta(seconds=1)

    revision = revise_cutoff(
        report,
        later,
    )

    result = monitor(
        case,
        [
            report,
            revision,
        ],
        as_of=later,
    )

    assert result["repeated_forecast_revision_count"] == 1

    assert result["unique_forecast_count"] == 1

    assert first_group(result)["scored_forecast_count"] == 1


def test_future_reconciliation_report_excluded(tmp_path):
    case, report = make_report(tmp_path)

    earlier = case["as_of"] - timedelta(seconds=1)

    result = monitor(
        case,
        [report],
        as_of=earlier,
    )

    assert result["excluded_future_report_count"] == 1

    assert result["unique_forecast_count"] == 0


def test_pending_to_reconciled_revision(tmp_path):
    case = make_case(tmp_path)

    early = case["origin"] + timedelta(seconds=30)

    empty_catalog = make_catalog(
        tmp_path,
        case,
        [],
        as_of=early,
    )

    pending = execute(
        case,
        empty_catalog,
        as_of=early,
    )

    catalog = positive_catalog(
        tmp_path,
        case,
    )

    resolved = execute(
        case,
        catalog,
    )

    result = monitor(
        case,
        [
            pending,
            resolved,
        ],
    )

    assert result["unique_forecast_count"] == 1

    assert first_group(result)["scored_forecast_count"] == 1


def test_latest_unresolved_revision_supersedes_old_score(
    tmp_path,
):
    case, resolved = make_report(tmp_path)

    later = case["as_of"] + timedelta(seconds=1)

    catalog = make_catalog(
        tmp_path,
        case,
        [],
        as_of=later,
    )

    unresolved = execute(
        case,
        catalog,
        as_of=later,
    )

    result = monitor(
        case,
        [
            resolved,
            unresolved,
        ],
        as_of=later,
    )

    assert result["unique_forecast_count"] == 1

    assert first_group(result)["scored_forecast_count"] == 0


def test_source_mismatch_rejected(tmp_path):
    case, report = make_report(tmp_path)

    with pytest.raises(
        ValueError,
        match="source mismatch",
    ):
        build_landslide_performance_report(
            reconciliation_reports=[report],
            source_origin="SIMULATED",
            as_of=case["as_of"],
        )


def test_modified_parent_report_rejected(tmp_path):
    case, report = make_report(tmp_path)

    report["status"] = "MODIFIED"

    with pytest.raises(ValueError):
        monitor(
            case,
            [report],
        )


def test_modified_nested_row_rejected(tmp_path):
    case, report = make_report(tmp_path)

    report["rows"][0]["calibrated_squared_score_error"] = 0.99

    seal(
        report,
        "reconciliation_report_sha256",
    )

    with pytest.raises(ValueError):
        monitor(
            case,
            [report],
        )


def test_resealed_incorrect_error_rejected(tmp_path):
    case, report = make_report(tmp_path)

    report["rows"][0]["raw_squared_score_error"] = 0.99

    reseal_report(report)

    with pytest.raises(
        ValueError,
        match="Incorrect score-error calculation",
    ):
        monitor(
            case,
            [report],
        )


def test_conflicting_same_cutoff_rejected(tmp_path):
    case, report = make_report(tmp_path)

    conflicting = deepcopy(report)

    conflicting["parent_outcome_report_sha256"] = "f" * 64

    conflicting["rows"][0]["parent_outcome_report_sha256"] = "f" * 64

    reseal_report(conflicting)

    with pytest.raises(
        ValueError,
        match="Conflicting reconciliation revisions",
    ):
        monitor(
            case,
            [
                report,
                conflicting,
            ],
        )


def test_changed_original_forecast_rejected(tmp_path):
    case, report = make_report(tmp_path)

    later = case["as_of"] + timedelta(seconds=1)

    revision = revise_cutoff(
        report,
        later,
    )

    revision["rows"][0]["forecast_window_sha256"] = "f" * 64

    reseal_report(revision)

    with pytest.raises(
        ValueError,
        match="Original forecast changed",
    ):
        monitor(
            case,
            [
                report,
                revision,
            ],
            as_of=later,
        )


def test_overlapping_windows_excluded():
    windows = [
        simple_window("A", 0, 10),
        simple_window("B", 5, 15),
        simple_window("C", 10, 20),
    ]

    selected = select_nonoverlapping_windows(windows)

    assert [window["forecast_id"] for window in selected] == [
        "A",
        "C",
    ]


def test_adjacent_windows_allowed():
    windows = [
        simple_window("A", 0, 10),
        simple_window("B", 10, 20),
        simple_window("C", 20, 30),
    ]

    selected = select_nonoverlapping_windows(windows)

    assert len(selected) == 3


def test_window_selection_ignores_outcome_labels():
    windows = [
        simple_window(
            "A",
            0,
            10,
            candidate_scoring_eligible=False,
        ),
        simple_window(
            "B",
            5,
            15,
            candidate_scoring_eligible=True,
        ),
    ]

    selected = select_nonoverlapping_windows(windows)

    assert len(selected) == 1

    assert selected[0]["forecast_id"] == "A"


def test_window_selection_is_deterministic():
    windows = [
        simple_window("B", 5, 15),
        simple_window("C", 10, 20),
        simple_window("A", 0, 10),
    ]

    first = select_nonoverlapping_windows(windows)

    second = select_nonoverlapping_windows(list(reversed(windows)))

    assert first == second


def test_horizon_groups_separated(tmp_path):
    case, report = make_report(tmp_path)

    row = report["rows"][0]

    changed = deepcopy(row)

    changed["horizon_seconds"] = 86400

    assert group_identity(row) != (group_identity(changed))

    assert case["entries"]


def test_model_artifact_groups_separated(tmp_path):
    _, report = make_report(tmp_path)

    row = report["rows"][0]

    changed = deepcopy(row)

    changed["artifact_sha256"] = "f" * 64

    assert group_identity(row) != (group_identity(changed))


def test_calibration_versions_separated(tmp_path):
    _, report = make_report(tmp_path)

    row = report["rows"][0]

    changed = deepcopy(row)

    changed["calibration_sha256"] = "f" * 64

    assert group_identity(row) != (group_identity(changed))


def test_recording_timing_strata_separated(tmp_path):
    _, report = make_report(tmp_path)

    row = report["rows"][0]

    changed = deepcopy(row)

    changed["full_window_prospective_at_recording"] = True

    assert group_identity(row) != (group_identity(changed))


def test_within_exploratory_policy(tmp_path):
    rows = make_scored_pair(tmp_path)

    group = summarize(rows)

    assert group["status"] == WITHIN_POLICY

    assert group["scored_forecast_count"] == 2

    assert group["unique_incident_count"] == 1

    assert group["scoring_coverage"] == 1.0

    assert group["retraining_review_requested"] is False


def test_high_brier_score_requests_review(tmp_path):
    rows = make_scored_pair(tmp_path)

    group = summarize(
        rows,
        policy=make_review_policy(
            maximum_candidate_brier_score=0.01,
        ),
    )

    assert group["status"] == REVIEW_REQUIRED

    assert "CANDIDATE_BRIER_SCORE_ABOVE_POLICY" in group["performance_review_reasons"]

    assert group["retraining_review_requested"] is True


def test_calibration_degradation_requests_review(tmp_path):
    rows = make_scored_pair(tmp_path)

    # Controlled unit fixture: raw scores perfectly match
    # candidate outcomes but calibrated scores do not.

    for row in rows:
        label = row["candidate_actual_outcome"]

        row["raw_development_score"] = float(label)

        row["raw_signed_score_error"] = 0.0

        row["raw_absolute_score_error"] = 0.0

        row["raw_squared_score_error"] = 0.0

        row["calibration_error_improvement"] = -row["calibrated_squared_score_error"]

    group = summarize(
        rows,
        policy=make_review_policy(
            maximum_calibration_degradation=0.01,
        ),
    )

    assert group["status"] == REVIEW_REQUIRED

    assert "CALIBRATION_DEGRADATION_ABOVE_POLICY" in group["performance_review_reasons"]


def test_insufficient_positive_outcomes(tmp_path):
    rows = make_scored_pair(tmp_path)

    group = summarize(
        rows,
        policy=make_review_policy(
            minimum_positive_examples=2,
        ),
    )

    assert group["status"] == INSUFFICIENT

    assert "INSUFFICIENT_POSITIVE_OUTCOMES" in group["insufficient_evidence_reasons"]


def test_insufficient_unique_incidents(tmp_path):
    rows = make_scored_pair(tmp_path)

    group = summarize(
        rows,
        policy=make_review_policy(
            minimum_unique_incidents=2,
        ),
    )

    assert group["status"] == INSUFFICIENT

    assert "INSUFFICIENT_UNIQUE_INCIDENTS" in group["insufficient_evidence_reasons"]


def test_insufficient_scoring_coverage(tmp_path):
    rows = make_scored_pair(tmp_path)

    rows[1]["candidate_scoring_eligible"] = False

    group = summarize(rows)

    assert group["status"] == INSUFFICIENT

    assert group["scoring_coverage"] == 0.5

    assert "INSUFFICIENT_SCORING_COVERAGE" in group["insufficient_evidence_reasons"]


def test_deterministic_monitoring(tmp_path):
    case, report = make_report(tmp_path)

    first = monitor(
        case,
        [report],
    )

    second = monitor(
        case,
        [deepcopy(report)],
    )

    assert first == second


def test_input_report_unchanged(tmp_path):
    case, report = make_report(tmp_path)

    before = deepcopy(report)

    monitor(
        case,
        [report],
    )

    assert report == before


def test_monitoring_group_checksum(tmp_path):
    case, report = make_report(tmp_path)

    group = deepcopy(
        first_group(
            monitor(
                case,
                [report],
            )
        )
    )

    expected = group.pop("monitoring_group_sha256")

    assert expected == canonical_sha256(group)


def test_monitoring_report_checksum(tmp_path):
    case, report = make_report(tmp_path)

    result = monitor(
        case,
        [report],
    )

    expected = result.pop("performance_report_sha256")

    assert expected == canonical_sha256(result)


def test_no_automatic_retraining_authorization(tmp_path):
    rows = make_scored_pair(tmp_path)

    group = summarize(
        rows,
        policy=make_review_policy(
            maximum_candidate_brier_score=0.01,
        ),
    )

    assert group["retraining_review_requested"] is True

    assert group["automatic_retraining_authorized"] is False


def test_no_production_authorization(tmp_path):
    case, report = make_report(tmp_path)

    result = monitor(
        case,
        [report],
    )

    assert result["production_approval"] is False

    assert result["field_performance_verified"] is False

    assert result["statistical_independence_verified"] is False

    assert result["automatic_warning_authorized"] is False

    assert result["champion_model_replaced"] is False
