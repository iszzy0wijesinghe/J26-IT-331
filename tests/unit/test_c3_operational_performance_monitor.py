"""Tests for GeoNex C3 operational performance monitoring."""

from copy import deepcopy
from datetime import timedelta

import pytest
from test_c3_operational_champion_selection import (
    ORIGIN,
)
from test_c3_operational_uncertainty_calibration import (
    calibration_history as shared_calibration_history,
)

from components.c3_forecasting import (
    operational_forecast_ledger as ledger,
)
from components.c3_forecasting import (
    operational_performance_monitor as monitor,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

calibration_history = shared_calibration_history


def execute_monitor(
    calibration_history,
    *,
    reports=None,
    reference_window_size=2,
    recent_window_size=2,
    minimum_samples=2,
    minimum_coverage=0.90,
    drift_mae_ratio=1.25,
):
    path, historical_reports = calibration_history

    if reports is None:
        reports = historical_reports

    return monitor.build_operational_performance_report(
        ledger_path=path,
        reconciliation_reports=reports,
        source_origin="PHYSICAL_DEMO",
        as_of=ORIGIN + timedelta(hours=12),
        reference_window_size=reference_window_size,
        recent_window_size=recent_window_size,
        minimum_samples=minimum_samples,
        minimum_coverage=minimum_coverage,
        drift_mae_ratio=drift_mae_ratio,
    )


def test_empty_ledger(tmp_path):
    path = tmp_path / "empty.sqlite3"

    ledger.initialize_ledger(path)

    report = monitor.build_operational_performance_report(
        ledger_path=path,
        reconciliation_reports=[],
        source_origin="PHYSICAL_DEMO",
        as_of=ledger.utc_now(),
    )

    assert report["status"] == "NO_MATURED_ISSUED_FORECASTS"

    assert report["monitoring_group_count"] == 0


def test_matured_target_count(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    assert report["matured_unique_target_count"] == 5

    assert report["monitoring_group_count"] == 1


def test_non_overlapping_windows(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    group = report["groups"][0]

    reference = group["reference_window"]

    recent = group["recent_window"]

    assert reference["issued_target_count"] == 2

    assert recent["issued_target_count"] == 2

    assert not set(reference["matched_prediction_ids"]).intersection(
        recent["matched_prediction_ids"]
    )

    assert reference["last_target_at"] < recent["first_target_at"]


def test_reference_mae(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    reference = report["groups"][0]["reference_window"]

    assert reference["mae"] == pytest.approx(0.025)


def test_recent_mae(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    recent = report["groups"][0]["recent_window"]

    assert recent["mae"] == pytest.approx(0.045)


def test_potential_error_drift(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    assert report["drift_review_required"] is True

    assert report["drift_review_group_count"] == 1

    assert report["groups"][0]["status"] == monitor.DRIFT

    assert report["groups"][0]["recent_to_reference_mae_ratio"] == pytest.approx(1.8)


def test_stable_under_configured_policy(
    calibration_history,
):
    report = execute_monitor(
        calibration_history,
        drift_mae_ratio=2.0,
    )

    assert report["stable_group_count"] == 1

    assert report["drift_review_required"] is False


def test_insufficient_reference_samples(
    calibration_history,
):
    report = execute_monitor(
        calibration_history,
        reference_window_size=4,
        recent_window_size=4,
        minimum_samples=3,
    )

    assert report["insufficient_evidence_group_count"] == 1


def test_missing_actual_reduces_coverage(
    calibration_history,
):
    _, reports = calibration_history

    report = execute_monitor(
        calibration_history,
        reports=reports[:-1],
        minimum_samples=1,
    )

    recent = report["groups"][0]["recent_window"]

    assert recent["issued_target_count"] == 2

    assert recent["verified_actual_count"] == 1

    assert recent["unresolved_target_count"] == 1

    assert recent["actual_coverage"] == 0.5

    assert report["insufficient_evidence_group_count"] == 1


def test_no_reconciled_actuals(
    calibration_history,
):
    report = execute_monitor(
        calibration_history,
        reports=[],
    )

    assert report["matured_unique_target_count"] == 5

    assert report["eligible_unique_actual_sample_count"] == 0

    assert report["groups"][0]["recent_window"]["mae"] is None


def test_duplicate_reports_not_counted(
    calibration_history,
):
    _, reports = calibration_history

    report = execute_monitor(
        calibration_history,
        reports=[*reports, *reports],
    )

    assert report["eligible_unique_actual_sample_count"] == 5

    assert report["matured_unique_target_count"] == 5


def test_persistence_baseline_comparison(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    recent = report["groups"][0]["recent_window"]

    assert recent["persistence_comparison_count"] == 2

    assert recent["persistence_mae"] == pytest.approx(0.045)

    assert recent["persistence_skill"] == pytest.approx(0.0)


def test_zero_reference_error():
    reference = {
        "verified_actual_count": 30,
        "actual_coverage": 1.0,
        "mae": 0.0,
    }

    recent = {
        "verified_actual_count": 30,
        "actual_coverage": 1.0,
        "mae": 0.01,
    }

    result = monitor.assess_performance_drift(
        reference=reference,
        recent=recent,
        minimum_samples=20,
        minimum_coverage=0.90,
        drift_mae_ratio=1.25,
    )

    assert result["status"] == monitor.ZERO_REFERENCE

    assert result["drift_review_required"] is True

    assert result["recent_to_reference_mae_ratio"] is None


def test_both_windows_zero_error():
    window = {
        "verified_actual_count": 30,
        "actual_coverage": 1.0,
        "mae": 0.0,
    }

    result = monitor.assess_performance_drift(
        reference=window,
        recent=window,
        minimum_samples=20,
        minimum_coverage=0.90,
        drift_mae_ratio=1.25,
    )

    assert result["status"] == monitor.STABLE


@pytest.mark.parametrize(
    "overrides",
    [
        {"reference_window_size": 0},
        {"recent_window_size": 0},
        {"minimum_samples": 100},
        {"minimum_coverage": 1.1},
        {"drift_mae_ratio": 1.0},
    ],
)
def test_invalid_monitoring_policy(overrides):
    policy = {
        "reference_window_size": 60,
        "recent_window_size": 30,
        "minimum_samples": 20,
        "minimum_coverage": 0.90,
        "drift_mae_ratio": 1.25,
    }

    policy.update(overrides)

    with pytest.raises(ValueError):
        monitor.validate_monitoring_policy(**policy)


def test_source_separation(
    calibration_history,
):
    path, reports = calibration_history

    report = monitor.build_operational_performance_report(
        ledger_path=path,
        reconciliation_reports=reports,
        source_origin="SIMULATED",
        as_of=ORIGIN + timedelta(hours=12),
    )

    assert report["monitoring_group_count"] == 0


def test_performance_report_integrity(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    payload = deepcopy(report)

    checksum = payload.pop("performance_monitor_sha256")

    assert canonical_sha256(payload) == checksum


def test_no_automatic_model_replacement(
    calibration_history,
):
    report = execute_monitor(calibration_history)

    assert report["drift_review_required"] is True

    assert report["automatic_retraining_authorized"] is False

    assert report["champion_replacement_authorized"] is False

    assert report["models_retrained"] is False

    assert report["production_approval"] is False
