"""Tests for GeoNex C3 dynamic forecast capability."""

from copy import deepcopy
from datetime import timedelta

import pytest
from test_c3_operational_champion_selection import (
    ORIGIN,
    make_inference,
    make_prediction,
)

from components.c3_forecasting import (
    operational_forecast_capability as capability,
)
from components.c3_forecasting.operational_champion_selection import (
    build_champion_projection,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.operational_uncertainty_calibration import (
    CALIBRATED,
    calibration_group_key,
    group_identity,
)


def make_interval(prediction):
    value = prediction["predicted_value"]

    return {
        **group_identity(calibration_group_key(prediction)),
        "prediction_id": prediction["prediction_id"],
        "forecast_origin": prediction["forecast_origin"],
        "target_at": prediction["target_at"],
        "predicted_value": value,
        "status": CALIBRATED,
        "interval_calibrated": True,
        "calibration_sample_count": 40,
        "nominal_coverage": 0.90,
        "lower_bound": value - 0.05,
        "upper_bound": value + 0.05,
    }


def make_monitoring_group(prediction):
    window = {
        "verified_actual_count": 30,
        "actual_coverage": 1.0,
        "persistence_comparison_count": 30,
        "persistence_skill": 0.20,
    }

    group = {
        **group_identity(calibration_group_key(prediction)),
        "status": "STABLE_UNDER_DEVELOPMENT_POLICY",
        "drift_review_required": False,
        "reference_window": deepcopy(window),
        "recent_window": deepcopy(window),
    }

    group["monitoring_group_sha256"] = canonical_sha256(group)

    return group


def assess(
    prediction=None,
    *,
    interval=None,
    group=None,
    monitoring_time=None,
    as_of=None,
    missing_interval=False,
    missing_monitoring=False,
):
    if prediction is None:
        prediction = make_prediction()

    if interval is None and not missing_interval:
        interval = make_interval(prediction)

    if group is None and not missing_monitoring:
        group = make_monitoring_group(prediction)

    return capability.assess_prediction_capability(
        prediction=prediction,
        interval=interval,
        monitoring_group=group,
        monitoring_time=(
            monitoring_time if monitoring_time is not None else ORIGIN - timedelta(minutes=1)
        ),
        as_of=(as_of if as_of is not None else ORIGIN + timedelta(minutes=5)),
        policy=capability.DEFAULT_POLICY,
    )


def make_reports(predictions):
    parent = make_inference(predictions)

    projection = build_champion_projection(
        inference_report=parent,
        predictions=predictions,
        selection_completed=bool(predictions),
    )

    decisions = [
        {
            **{
                field: prediction[field]
                for field in (
                    "source_origin",
                    "zone_id",
                    "sensor_instance_id",
                    "family",
                    "canonical_unit",
                    "calibration_version",
                    "horizon_seconds",
                )
            },
            "selected_prediction_id": (prediction["prediction_id"]),
        }
        for prediction in predictions
    ]

    champion = {
        "selection_version": ("operational-champion-selection-1.0.0"),
        "source_origin": parent["source_origin"],
        "forecast_origin": parent["forecast_origin"],
        "snapshot_sha256": parent["snapshot_sha256"],
        "parent_inference_report_sha256": (parent["inference_report_sha256"]),
        "selection_group_count": len(predictions),
        "selected_champion_count": len(predictions),
        "champion_projection": projection,
        "decisions": decisions,
        "production_approval": False,
    }

    champion["champion_selection_sha256"] = canonical_sha256(champion)

    uncertainty = {
        "uncertainty_version": ("operational-uncertainty-calibration-1.0.0"),
        "source_origin": parent["source_origin"],
        "forecast_origin": parent["forecast_origin"],
        "calibration_cutoff": parent["forecast_origin"],
        "snapshot_sha256": parent["snapshot_sha256"],
        "parent_inference_report_sha256": (parent["inference_report_sha256"]),
        "input_prediction_count": len(predictions),
        "prediction_intervals": [make_interval(prediction) for prediction in predictions],
        "production_approval": False,
    }

    uncertainty["uncertainty_report_sha256"] = canonical_sha256(uncertainty)

    performance = {
        "monitor_version": ("operational-performance-monitor-1.0.0"),
        "source_origin": parent["source_origin"],
        "monitored_as_of": (ORIGIN - timedelta(minutes=1)).isoformat(),
        "monitoring_group_count": len(predictions),
        "groups": [make_monitoring_group(prediction) for prediction in predictions],
        "production_approval": False,
    }

    performance["performance_monitor_sha256"] = canonical_sha256(performance)

    return champion, uncertainty, performance


def execute(predictions):
    champion, uncertainty, performance = make_reports(predictions)

    return capability.build_operational_capability_report(
        champion_report=champion,
        uncertainty_report=uncertainty,
        performance_report=performance,
        as_of=ORIGIN + timedelta(minutes=5),
    )


def test_supported_horizon():
    result = assess()

    assert result["development_evidence_supported"] is True

    assert result["currently_available"] is True


def test_missing_uncertainty():
    result = assess(missing_interval=True)

    assert result["currently_available"] is False

    assert "UNCERTAINTY_RECORD_MISSING" in result["evidence_reasons"]


def test_uncalibrated_interval():
    prediction = make_prediction()

    interval = make_interval(prediction)

    interval["interval_calibrated"] = False

    result = assess(
        prediction,
        interval=interval,
    )

    assert result["development_evidence_supported"] is False


def test_insufficient_calibration_samples():
    prediction = make_prediction()

    interval = make_interval(prediction)

    interval["calibration_sample_count"] = 10

    result = assess(
        prediction,
        interval=interval,
    )

    assert "INSUFFICIENT_CALIBRATION_SAMPLES" in result["evidence_reasons"]


def test_missing_monitoring():
    result = assess(missing_monitoring=True)

    assert "MODEL_MONITORING_EVIDENCE_MISSING" in result["evidence_reasons"]


def test_future_monitoring_evidence_excluded():
    result = assess(monitoring_time=ORIGIN + timedelta(minutes=1))

    assert result["currently_available"] is False

    assert "MONITORING_EVIDENCE_AFTER_FORECAST_ORIGIN" in result["evidence_reasons"]


def test_stale_monitoring_excluded():
    result = assess(monitoring_time=ORIGIN - timedelta(days=2))

    assert "MONITORING_EVIDENCE_STALE" in result["evidence_reasons"]


def test_drift_review_blocks_support():
    prediction = make_prediction()

    group = make_monitoring_group(prediction)

    group["status"] = "POTENTIAL_ERROR_DRIFT_REVIEW_REQUIRED"

    group["drift_review_required"] = True

    result = assess(
        prediction,
        group=group,
    )

    assert "MODEL_PERFORMANCE_NOT_STABLE" in result["evidence_reasons"]


def test_poor_actual_coverage():
    prediction = make_prediction()

    group = make_monitoring_group(prediction)

    group["recent_window"]["actual_coverage"] = 0.50

    result = assess(
        prediction,
        group=group,
    )

    assert "RECENT_WINDOW_INSUFFICIENT_ACTUAL_COVERAGE" in result["evidence_reasons"]


def test_insufficient_persistence_improvement():
    prediction = make_prediction()

    group = make_monitoring_group(prediction)

    group["recent_window"]["persistence_skill"] = -0.10

    result = assess(
        prediction,
        group=group,
    )

    assert result["currently_available"] is False


def test_incomplete_baseline_comparison():
    prediction = make_prediction()

    group = make_monitoring_group(prediction)

    group["recent_window"]["persistence_comparison_count"] = 10

    result = assess(
        prediction,
        group=group,
    )

    assert "RECENT_WINDOW_INCOMPLETE_BASELINE_COMPARISON" in result["evidence_reasons"]


def test_stale_forecast_not_currently_available():
    prediction = make_prediction(
        horizon_seconds=86400,
    )

    result = assess(
        prediction,
        as_of=ORIGIN + timedelta(hours=2),
    )

    assert result["development_evidence_supported"] is True

    assert result["currently_available"] is False

    assert "FORECAST_ORIGIN_STALE" in result["availability_reasons"]


def test_matured_forecast_not_available():
    prediction = make_prediction(
        horizon_seconds=300,
    )

    result = assess(
        prediction,
        as_of=ORIGIN + timedelta(minutes=10),
    )

    assert "FORECAST_TARGET_ALREADY_MATURED" in result["availability_reasons"]


def test_empty_capability():
    report = execute([])

    assert report["status"] == "NO_FORECAST_CAPABILITY_CANDIDATES"

    assert report["currently_available_target_count"] == 0

    assert report["maximum_available_horizon_seconds"] is None


def test_exact_dynamic_horizons():
    predictions = [
        make_prediction(
            model_id=f"model_{index}",
            horizon_seconds=horizon,
        )
        for index, horizon in enumerate([1800, 3600, 21600, 86400, 31536000])
    ]

    report = execute(predictions)

    assert report["available_horizons_seconds"] == [
        1800,
        3600,
        21600,
        86400,
        31536000,
    ]

    assert report["maximum_available_horizon_seconds"] == 31536000

    assert report["continuous_coverage_verified"] is False


def test_zone_shared_horizon():
    first = make_prediction(
        model_id="model_a",
        sensor_id="SM-01",
        horizon_seconds=3600,
    )

    second = make_prediction(
        model_id="model_b",
        sensor_id="SM-02",
        horizon_seconds=3600,
    )

    third = make_prediction(
        model_id="model_c",
        sensor_id="SM-01",
        horizon_seconds=86400,
    )

    report = execute([first, second, third])

    zone = report["zones"][0]

    assert zone["shared_available_horizons_seconds"] == [3600]

    assert zone["complete_zone_sensor_coverage_verified"] is False


def test_parent_report_tampering():
    champion, uncertainty, performance = make_reports([make_prediction()])

    uncertainty["snapshot_sha256"] = "9" * 64

    with pytest.raises(
        ValueError,
        match="checksum",
    ):
        capability.build_operational_capability_report(
            champion_report=champion,
            uncertainty_report=uncertainty,
            performance_report=performance,
            as_of=ORIGIN + timedelta(minutes=5),
        )


def test_capability_report_integrity():
    report = execute([make_prediction()])

    payload = deepcopy(report)

    checksum = payload.pop("capability_report_sha256")

    assert canonical_sha256(payload) == checksum


def test_no_landslide_capability_claim():
    report = execute([make_prediction()])

    assert report["landslide_forecasting_capability_verified"] is False

    assert report["physical_safety_validated"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
