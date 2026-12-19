"""Tests for date-wise C3 environmental research timelines."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.environmental_forecast_timeline import (
    build_environmental_timeline,
)

ORIGIN = datetime(
    2022,
    1,
    1,
    0,
    0,
    tzinfo=UTC,
)

DATASET_SHA = "a" * 64

SELECTION_SHA = "b" * 64

TEST_SHA = "c" * 64


def make_capability():
    """Create a research horizon capability fixture."""

    return {
        "capability_version": ("environmental-horizon-capability-1.0.0"),
        "data_purpose": "RESEARCH",
        "parent_dataset_sha256": DATASET_SHA,
        "selection_report_sha256": SELECTION_SHA,
        "source_test_report_sha256": TEST_SHA,
        "planned_horizons_seconds": [
            1800,
            3600,
        ],
        "production_approval": False,
        "sensors": [
            {
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "horizons": [
                    {
                        "horizon_seconds": 1800,
                        "test_status": ("MEETS_RESEARCH_TEST_SCREEN"),
                        "selected_strategy": "BASELINE",
                        "selected_model": "persistence",
                        "mae": 0.01,
                        "rmse": 0.02,
                    },
                    {
                        "horizon_seconds": 3600,
                        "test_status": "REVIEW_REQUIRED",
                        "selected_strategy": "ML",
                        "selected_model": "residual_ridge",
                        "mae": 0.03,
                        "rmse": 0.04,
                    },
                ],
            }
        ],
    }


def make_threshold_report():
    """Create a research reference report."""

    return {
        "threshold_version": ("adaptive-environmental-thresholds-1.0.0"),
        "data_purpose": "RESEARCH",
        "source_id": "HH-RESEARCH",
        "parent_dataset_sha256": DATASET_SHA,
        "production_approval": False,
        "sensors": [
            {
                "source_id": "HH-RESEARCH",
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "as_of": (ORIGIN - timedelta(days=1)).isoformat(),
                "threshold_status": ("RESEARCH_REFERENCE_AVAILABLE"),
                "tied_thresholds": False,
                "thresholds": {
                    "lower_tail": 0.10,
                    "lower_typical": 0.20,
                    "upper_typical": 0.40,
                    "upper_tail": 0.50,
                },
            }
        ],
    }


def make_uncertainty_report():
    """Create an uncertainty-readiness report."""

    return {
        "calibration_version": ("environmental-uncertainty-1.0.0"),
        "data_purpose": "RESEARCH",
        "production_approval": False,
        "selection_report_sha256": SELECTION_SHA,
        "source_test_report_sha256": TEST_SHA,
        "as_of": (ORIGIN - timedelta(days=1)).isoformat(),
        "groups": [
            {
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "horizon_seconds": 1800,
                "selected_strategy": "BASELINE",
                "selected_model": "persistence",
                "calibration_status": ("NO_CALIBRATION_DATA"),
                "requested_coverage": 0.90,
                "interval_available": False,
                "interval_radius": None,
            }
        ],
    }


def make_prediction(
    *,
    horizon=1800,
    value=0.35,
    origin=ORIGIN,
    sensor="SM-01",
    zone="ZONE-A",
    strategy="BASELINE",
    model="persistence",
):
    """Create an archived research forecast record."""

    return {
        "partition": "TEST",
        "zone_id": zone,
        "sensor_instance_id": sensor,
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "forecast_origin": origin.isoformat(),
        "target_at": (origin + timedelta(seconds=horizon)).isoformat(),
        "horizon_seconds": horizon,
        "selected_strategy": strategy,
        "selected_model": model,
        "predicted_value": value,
        "actual_value": 0.999,
        "production_approval": False,
    }


def build(
    records=None,
    **kwargs,
):
    """Compose one test timeline."""

    if records is None:
        records = [make_prediction()]

    return build_environmental_timeline(
        capability=kwargs.get(
            "capability",
            make_capability(),
        ),
        threshold_report=kwargs.get(
            "thresholds",
            make_threshold_report(),
        ),
        uncertainty_report=kwargs.get(
            "uncertainty",
            make_uncertainty_report(),
        ),
        prediction_records=records,
        forecast_origin=kwargs.get(
            "forecast_origin",
            ORIGIN,
        ),
        requested_horizons=kwargs.get("horizons"),
        maximum_reference_age_days=kwargs.get(
            "maximum_reference_age_days",
            7,
        ),
    )


def first_point(report):
    """Return the first chronological sensor forecast."""

    return report["timeline"][0]["sensors"][0]


def test_timeline_generated():
    report = build()

    assert report["timeline_target_count"] == 2

    assert report["sensor_count"] == 1

    assert report["total_forecast_points"] == 2

    assert report["available_forecast_points"] == 1


def test_exact_future_target_date():
    point = first_point(build())

    assert point["target_at"] == (ORIGIN + timedelta(minutes=30)).isoformat()


def test_archived_prediction_preserved():
    point = first_point(build())

    assert point["predicted_value"] == 0.35

    assert point["forecast_available"] is True

    assert point["forecast_status"] == ("ARCHIVED_RESEARCH_PREDICTION")


def test_actual_value_not_used():
    point = first_point(build())

    assert point["predicted_value"] != 0.999

    assert "actual_value" not in point


def test_correct_reference_classification():
    point = first_point(build())

    assert point["reference_classification"] == ("TYPICAL")


def test_upper_tail_reference():
    report = build([make_prediction(value=0.60)])

    assert first_point(report)["reference_classification"] == "UPPER_TAIL"


def test_missing_uncertainty():
    point = first_point(build())

    assert point["interval_available"] is False

    assert point["lower_bound"] is None

    assert point["upper_bound"] is None


def test_exploratory_interval_preserved():
    uncertainty = make_uncertainty_report()

    group = uncertainty["groups"][0]

    group["interval_available"] = True

    group["interval_radius"] = 0.02

    point = first_point(build(uncertainty=uncertainty))

    assert point["lower_bound"] == pytest.approx(0.33)

    assert point["upper_bound"] == pytest.approx(0.37)

    assert point["coverage_verified"] is False


def test_future_calibration_rejected():
    uncertainty = make_uncertainty_report()

    uncertainty["as_of"] = (ORIGIN + timedelta(days=1)).isoformat()

    group = uncertainty["groups"][0]

    group["interval_available"] = True

    group["interval_radius"] = 0.02

    point = first_point(build(uncertainty=uncertainty))

    assert point["interval_status"] == ("CALIBRATION_UNAVAILABLE_AT_ORIGIN")

    assert point["interval_available"] is False


def test_future_reference_not_used():
    thresholds = make_threshold_report()

    thresholds["sensors"][0]["as_of"] = (ORIGIN + timedelta(days=1)).isoformat()

    point = first_point(build(thresholds=thresholds))

    assert point["reference_status"] == ("REFERENCE_NOT_AVAILABLE_AT_ORIGIN")

    assert point["reference_classification"] is None


def test_stale_reference_not_used():
    thresholds = make_threshold_report()

    thresholds["sensors"][0]["as_of"] = (ORIGIN - timedelta(days=30)).isoformat()

    point = first_point(build(thresholds=thresholds))

    assert point["reference_status"] == ("STALE_REFERENCE_SNAPSHOT")

    assert point["reference_classification"] is None


def test_tied_thresholds_not_classified():
    thresholds = make_threshold_report()

    thresholds["sensors"][0]["tied_thresholds"] = True

    point = first_point(build(thresholds=thresholds))

    assert point["reference_status"] == ("TIED_REFERENCE_REQUIRES_REVIEW")

    assert point["reference_classification"] is None


def test_unavailable_threshold_profile():
    thresholds = make_threshold_report()

    profile = thresholds["sensors"][0]

    profile["thresholds"] = None

    profile["threshold_status"] = "STALE_REFERENCE"

    point = first_point(build(thresholds=thresholds))

    assert point["reference_status"] == ("STALE_REFERENCE")

    assert point["reference_classification"] is None


def test_review_group_blocked():
    records = [
        make_prediction(),
        make_prediction(
            horizon=3600,
            model="residual_ridge",
            strategy="ML",
            value=0.40,
        ),
    ]

    report = build(records)

    point = report["timeline"][1]["sensors"][0]

    assert point["forecast_status"] == ("BLOCKED_BY_RESEARCH_SCREEN")

    assert point["predicted_value"] is None


def test_unsupported_horizon_preserved():
    report = build(
        horizons=[
            1800,
            7200,
        ]
    )

    point = report["timeline"][1]["sensors"][0]

    assert point["forecast_status"] == ("UNTESTED_HORIZON")

    assert point["predicted_value"] is None


def test_long_requested_horizon_not_extrapolated():
    report = build(
        horizons=[
            1800,
            31536000,
        ]
    )

    point = report["timeline"][1]["sensors"][0]

    assert point["forecast_available"] is False

    assert point["forecast_status"] == ("UNTESTED_HORIZON")


def test_unavailable_prediction_not_zero():
    report = build([make_prediction(value=None)])

    point = first_point(report)

    assert point["forecast_status"] == ("PREDICTION_UNAVAILABLE")

    assert point["predicted_value"] is None


def test_zero_prediction_preserved():
    report = build([make_prediction(value=0.0)])

    point = first_point(report)

    assert point["predicted_value"] == 0.0

    assert point["forecast_available"] is True


def test_missing_archived_prediction():
    capability = make_capability()

    record = capability["sensors"][0]["horizons"][1]

    record["test_status"] = "MEETS_RESEARCH_TEST_SCREEN"

    report = build(capability=capability)

    point = report["timeline"][1]["sensors"][0]

    assert point["forecast_status"] == ("NO_ARCHIVED_PREDICTION")


def test_invalid_physical_prediction_blocked():
    report = build([make_prediction(value=1.50)])

    point = first_point(report)

    assert point["forecast_status"] == ("INVALID_PREDICTED_RANGE")

    assert point["forecast_available"] is False


def test_duplicate_origin_prediction_rejected():
    record = make_prediction()

    with pytest.raises(
        ValueError,
        match="Duplicate prediction",
    ):
        build(
            [
                record,
                record,
            ]
        )


def test_wrong_prediction_model_rejected():
    with pytest.raises(
        ValueError,
        match="identity mismatch",
    ):
        build([make_prediction(model="random_forest")])


def test_wrong_prediction_target_rejected():
    record = make_prediction()

    record["target_at"] = (ORIGIN + timedelta(hours=3)).isoformat()

    with pytest.raises(
        ValueError,
        match="target mismatch",
    ):
        build([record])


def test_unknown_origin_rejected():
    with pytest.raises(
        ValueError,
        match="No archived predictions",
    ):
        build(
            forecast_origin=(ORIGIN + timedelta(days=1)),
        )


def test_other_origins_ignored():
    records = [
        make_prediction(),
        make_prediction(
            origin=(ORIGIN + timedelta(days=1)),
            value=0.90,
        ),
    ]

    report = build(records)

    assert first_point(report)["predicted_value"] == 0.35


def test_dataset_identity_mismatch():
    thresholds = make_threshold_report()

    thresholds["parent_dataset_sha256"] = "wrong-dataset"

    with pytest.raises(
        ValueError,
        match="dataset identity mismatch",
    ):
        build(thresholds=thresholds)


def test_model_selection_identity_mismatch():
    uncertainty = make_uncertainty_report()

    uncertainty["selection_report_sha256"] = "wrong-selection"

    with pytest.raises(
        ValueError,
        match="model selection identity mismatch",
    ):
        build(uncertainty=uncertainty)


def test_no_automatic_warning():
    report = build()

    assert report["new_forecasts_generated"] is False

    assert report["archived_predictions_used"] is True

    assert report["capability_screen_applied_post_test"] is True

    assert report["landslide_prediction_validated"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False

    point = first_point(report)

    assert point["landslide_probability"] is None

    assert point["landslide_risk_status"] == ("NOT_VALIDATED")
