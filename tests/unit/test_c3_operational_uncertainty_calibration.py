"""Tests for GeoNex C3 development uncertainty calibration."""

from copy import deepcopy
from datetime import timedelta

import pytest
from test_c3_operational_champion_selection import (
    ORIGIN,
    make_inference,
    make_prediction,
)
from test_c3_operational_forecast_ledger import (
    make_reconciliation,
    resign_reconciliation,
)

from components.c3_forecasting import (
    operational_forecast_ledger as ledger,
)
from components.c3_forecasting import (
    operational_uncertainty_calibration as uncertainty,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


def make_shifted_prediction(
    *,
    offset_hours=0,
    model_id="model_a",
    horizon_seconds=3600,
    predicted_value=0.40,
):
    prediction = make_prediction(
        model_id=model_id,
        horizon_seconds=horizon_seconds,
        predicted_value=predicted_value,
    )

    origin = ORIGIN + timedelta(hours=offset_hours)

    prediction["forecast_origin"] = origin.isoformat()

    prediction["target_at"] = (origin + timedelta(seconds=horizon_seconds)).isoformat()

    identity = {
        field: prediction[field]
        for field in (
            "snapshot_sha256",
            "model_id",
            "model_artifact_sha256",
            "source_origin",
            "zone_id",
            "sensor_instance_id",
            "forecast_origin",
            "horizon_seconds",
            "target_at",
        )
    }

    prediction["prediction_id"] = canonical_sha256(identity)

    return prediction


@pytest.fixture
def calibration_history(
    monkeypatch,
    tmp_path,
):
    """Create real local ledger records and controlled actuals."""

    path = tmp_path / "calibration_ledger.sqlite3"

    clock = {"now": ORIGIN}

    monkeypatch.setattr(
        ledger,
        "utc_now",
        lambda: clock["now"],
    )

    reports = []

    for index, actual in enumerate([0.41, 0.42, 0.43, 0.44, 0.45]):
        prediction = make_shifted_prediction(
            offset_hours=index * 2,
        )

        clock["now"] = ledger.parse_timestamp(prediction["forecast_origin"]) + timedelta(minutes=5)

        issuance = ledger.record_forecasts(
            inference_report=make_inference([prediction]),
            ledger_path=path,
        )

        assert issuance["newly_recorded_count"] == 1

        report = make_reconciliation(
            prediction,
            actual_value=actual,
        )

        report["rows"][0]["actual_event_id"] = f"golden-event-{index}"

        report["rows"][0]["actual_observation_id"] = f"golden-observation-{index}"

        reports.append(resign_reconciliation(report))

    clock["now"] = ORIGIN + timedelta(hours=24)

    return path, reports


def execute_uncertainty(
    calibration_history,
    *,
    prediction=None,
    reports=None,
    nominal_coverage=0.80,
    minimum_samples=5,
):
    path, historical_reports = calibration_history

    if prediction is None:
        prediction = make_shifted_prediction(offset_hours=12)

    if reports is None:
        reports = historical_reports

    return uncertainty.build_operational_uncertainty_report(
        inference_report=make_inference([prediction]),
        reconciliation_reports=reports,
        ledger_path=path,
        nominal_coverage=nominal_coverage,
        minimum_samples=minimum_samples,
    )


def test_finite_sample_quantile():
    result = uncertainty.residual_quantile(
        [0.01, 0.02, 0.03, 0.04, 0.05],
        nominal_coverage=0.80,
        minimum_samples=5,
    )

    assert result["status"] == uncertainty.CALIBRATED

    assert result["quantile_rank"] == 5

    assert result["interval_radius"] == 0.05


def test_unsorted_residuals():
    result = uncertainty.residual_quantile(
        [0.05, 0.01, 0.04, 0.02, 0.03],
        nominal_coverage=0.50,
        minimum_samples=5,
    )

    assert result["quantile_rank"] == 3

    assert result["interval_radius"] == 0.03


def test_insufficient_samples():
    result = uncertainty.residual_quantile(
        [0.01, 0.02],
        nominal_coverage=0.90,
        minimum_samples=30,
    )

    assert result["status"] == uncertainty.INSUFFICIENT

    assert result["interval_radius"] is None


def test_unavailable_finite_sample_rank():
    result = uncertainty.residual_quantile(
        [0.01, 0.02, 0.03],
        nominal_coverage=0.99,
        minimum_samples=3,
    )

    assert result["status"] == uncertainty.INSUFFICIENT


@pytest.mark.parametrize(
    "coverage",
    [
        0.0,
        1.0,
        -0.2,
        float("nan"),
        True,
    ],
)
def test_invalid_nominal_coverage(coverage):
    with pytest.raises(ValueError):
        uncertainty.validate_coverage(coverage)


@pytest.mark.parametrize(
    "residual",
    [
        -0.01,
        float("nan"),
        float("inf"),
        True,
    ],
)
def test_invalid_residual(residual):
    with pytest.raises(ValueError):
        uncertainty.residual_quantile(
            [residual],
            nominal_coverage=0.50,
            minimum_samples=1,
        )


def test_zero_residual_preserved():
    result = uncertainty.residual_quantile(
        [0.0] * 30,
        nominal_coverage=0.90,
        minimum_samples=30,
    )

    assert result["interval_radius"] == 0.0


def test_no_forecasts(
    tmp_path,
):
    report = uncertainty.build_operational_uncertainty_report(
        inference_report=make_inference([]),
        reconciliation_reports=[],
        ledger_path=tmp_path / "unused.sqlite3",
    )

    assert report["status"] == "NO_FORECASTS_FOR_UNCERTAINTY"

    assert report["calibrated_prediction_count"] == 0


def test_no_calibration_evidence(
    tmp_path,
):
    report = uncertainty.build_operational_uncertainty_report(
        inference_report=make_inference([make_prediction()]),
        reconciliation_reports=[],
        ledger_path=tmp_path / "unused.sqlite3",
    )

    interval = report["prediction_intervals"][0]

    assert interval["status"] == uncertainty.INSUFFICIENT

    assert interval["lower_bound"] is None

    assert interval["upper_bound"] is None


def test_calibrated_interval(
    calibration_history,
):
    report = execute_uncertainty(calibration_history)

    interval = report["prediction_intervals"][0]

    assert report["eligible_unique_sample_count"] == 5

    assert report["calibrated_prediction_count"] == 1

    assert interval["interval_radius"] == pytest.approx(0.05)

    assert interval["lower_bound"] == pytest.approx(0.35)

    assert interval["upper_bound"] == pytest.approx(0.45)


def test_duplicate_reports_not_counted(
    calibration_history,
):
    _, reports = calibration_history

    report = execute_uncertainty(
        calibration_history,
        reports=[*reports, *reports],
    )

    assert report["eligible_unique_sample_count"] == 5

    assert report["evidence_statistics"]["duplicate_prediction_count"] == 5


def test_conflicting_reconciliation_excluded(
    calibration_history,
):
    _, reports = calibration_history

    conflicting = deepcopy(reports[0])

    row = conflicting["rows"][0]

    row["actual_value"] = 0.49

    row["signed_error"] = row["actual_value"] - row["predicted_value"]

    row["absolute_error"] = abs(row["signed_error"])

    row["squared_error"] = row["signed_error"] ** 2

    resign_reconciliation(conflicting)

    report = execute_uncertainty(
        calibration_history,
        reports=[*reports, conflicting],
    )

    assert report["eligible_unique_sample_count"] == 4

    assert report["evidence_statistics"]["conflicting_prediction_count"] == 1


def test_future_evidence_excluded(
    calibration_history,
):
    report = execute_uncertainty(
        calibration_history,
        prediction=make_shifted_prediction(offset_hours=4),
    )

    assert report["eligible_unique_sample_count"] == 2

    assert report["evidence_statistics"]["excluded_late_report_count"] == 3

    assert report["calibrated_prediction_count"] == 0


def test_model_specific_calibration(
    calibration_history,
):
    report = execute_uncertainty(
        calibration_history,
        prediction=make_shifted_prediction(
            offset_hours=12,
            model_id="model_b",
        ),
    )

    assert report["calibrated_prediction_count"] == 0


def test_horizon_specific_calibration(
    calibration_history,
):
    report = execute_uncertainty(
        calibration_history,
        prediction=make_shifted_prediction(
            offset_hours=12,
            horizon_seconds=86400,
        ),
    )

    assert report["calibrated_prediction_count"] == 0


def test_artifact_version_change_excluded(
    calibration_history,
):
    prediction = make_shifted_prediction(offset_hours=12)

    prediction["model_artifact_sha256"] = "9" * 64

    report = execute_uncertainty(
        calibration_history,
        prediction=prediction,
    )

    assert report["calibrated_prediction_count"] == 0


def test_sensor_calibration_change_excluded(
    calibration_history,
):
    prediction = make_shifted_prediction(offset_hours=12)

    prediction["calibration_version"] = "2.0.0"

    report = execute_uncertainty(
        calibration_history,
        prediction=prediction,
    )

    assert report["calibrated_prediction_count"] == 0


def test_original_inference_not_modified(
    calibration_history,
):
    path, reports = calibration_history

    inference = make_inference([make_shifted_prediction(offset_hours=12)])

    original = deepcopy(inference)

    uncertainty.build_operational_uncertainty_report(
        inference_report=inference,
        reconciliation_reports=reports,
        ledger_path=path,
        nominal_coverage=0.80,
        minimum_samples=5,
    )

    assert inference == original


def test_report_checksum(
    calibration_history,
):
    report = execute_uncertainty(calibration_history)

    payload = deepcopy(report)

    checksum = payload.pop("uncertainty_report_sha256")

    assert canonical_sha256(payload) == checksum


def test_no_production_approval(
    calibration_history,
):
    report = execute_uncertainty(calibration_history)

    assert report["production_approval"] is False

    assert report["automatic_learning_performed"] is False

    assert report["empirical_future_coverage_verified"] is False

    assert report["landslide_probability_calculated"] is False

    assert report["independent_test_used_for_calibration"] is False
