"""Tests for the C3 dynamic operational forecast timeline."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.operational_forecast_timeline import (
    build_operational_forecast_timeline,
    describe_horizon,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

ORIGIN = datetime(
    2026,
    12,
    20,
    18,
    0,
    tzinfo=UTC,
)

SNAPSHOT_SHA256 = "a" * 64


def make_prediction(
    *,
    sensor="SM-01",
    zone="ZONE-A",
    horizon=3600,
    model="model-01",
    value=0.45,
    family="soil_moisture",
    unit="fraction",
):
    """Create a synthetic development forecast fixture."""

    target = ORIGIN + timedelta(seconds=horizon)

    identity = {
        "snapshot_sha256": SNAPSHOT_SHA256,
        "model_id": model,
        "model_artifact_sha256": "b" * 64,
        "source_origin": "PHYSICAL_DEMO",
        "zone_id": zone,
        "sensor_instance_id": sensor,
        "forecast_origin": ORIGIN.isoformat(),
        "horizon_seconds": horizon,
        "target_at": target.isoformat(),
    }

    return {
        **identity,
        "prediction_id": canonical_sha256(identity),
        "model_name": "ridge",
        "model_contract_sha256": "c" * 64,
        "registration_receipt_sha256": ("d" * 64),
        "family": family,
        "canonical_unit": unit,
        "calibration_version": "1.0.0",
        "predicted_value": value,
        "persistence_value": 0.40,
        "prediction_status": ("DEVELOPMENT_SENSOR_FORECAST"),
        "uncertainty_status": "NOT_CALIBRATED",
        "prediction_interval_lower": None,
        "prediction_interval_upper": None,
        "actual_value": None,
        "actual_reconciled": False,
        "landslide_prediction_generated": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def seal_report(report):
    """Calculate the report integrity checksum."""

    report.pop(
        "inference_report_sha256",
        None,
    )

    report["inference_report_sha256"] = canonical_sha256(report)

    return report


def make_report(predictions=None):
    """Build an inference report test fixture."""

    predictions = [] if predictions is None else predictions

    report = {
        "inference_version": ("operational-ml-inference-1.0.0"),
        "status": (
            "DEVELOPMENT_FORECASTS_GENERATED" if predictions else "NO_REGISTERED_MODEL_CANDIDATES"
        ),
        "source_origin": "PHYSICAL_DEMO",
        "forecast_origin": ORIGIN.isoformat(),
        "snapshot_sha256": SNAPSHOT_SHA256,
        "requested_horizon_seconds": None,
        "registered_model_count": len(predictions),
        "rejected_manifest_count": 0,
        "prediction_count": len(predictions),
        "generated_horizons_seconds": sorted(
            {prediction["horizon_seconds"] for prediction in predictions}
        ),
        "predictions": predictions,
        "predictions_generated": bool(predictions),
        "development_forecasts_only": True,
        "models_retrained": False,
        "champion_selection_completed": False,
        "landslide_predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    return seal_report(report)


def test_empty_inference_report():
    report = build_operational_forecast_timeline(make_report())

    assert report["status"] == "NO_SENSOR_FORECASTS"

    assert report["sensor_timeline_count"] == 0

    assert report["maximum_available_horizon_seconds"] is None

    assert report["timeline_generated"] is False


def test_single_forecast_point():
    result = build_operational_forecast_timeline(make_report([make_prediction()]))

    point = result["sensors"][0]["timeline_points"][0]

    assert point["predicted_value"] == 0.45

    assert point["status"] == "FORECAST_AVAILABLE"

    assert result["available_timeline_point_count"] == 1


def test_dynamic_horizons():
    horizons = [
        1800,
        3600,
        86400,
        604800,
        2592000,
    ]

    predictions = [make_prediction(horizon=horizon) for horizon in horizons]

    result = build_operational_forecast_timeline(make_report(predictions))

    assert result["available_horizons_seconds"] == horizons

    assert result["maximum_available_horizon_seconds"] == 2592000


def test_year_length_horizon():
    prediction = make_prediction(horizon=31536000)

    result = build_operational_forecast_timeline(make_report([prediction]))

    assert result["maximum_available_horizon_seconds"] == 31536000

    assert result["maximum_available_horizon_label"] == "365d"


def test_exact_target_timestamp():
    prediction = make_prediction(horizon=3600)

    result = build_operational_forecast_timeline(make_report([prediction]))

    point = result["sensors"][0]["timeline_points"][0]

    assert point["target_at"] == (ORIGIN + timedelta(hours=1)).isoformat()


def test_sri_lanka_timezone():
    result = build_operational_forecast_timeline(
        make_report([make_prediction()]),
        timezone_name="Asia/Colombo",
    )

    point = result["sensors"][0]["timeline_points"][0]

    assert point["local_target_at"] == "2026-12-21T00:30:00+05:30"

    assert point["local_date"] == "2026-12-21"


def test_date_wise_grouping():
    predictions = [
        make_prediction(horizon=1800),
        make_prediction(horizon=3600),
        make_prediction(horizon=86400),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    groups = result["sensors"][0]["date_groups"]

    assert groups[0]["local_date"] == "2026-12-21"

    assert groups[0]["point_count"] == 3


def test_multiple_calendar_dates():
    predictions = [
        make_prediction(horizon=3600),
        make_prediction(horizon=172800),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    groups = result["sensors"][0]["date_groups"]

    assert len(groups) == 2

    assert [group["local_date"] for group in groups] == [
        "2026-12-21",
        "2026-12-22",
    ]


def test_chronological_order():
    predictions = [
        make_prediction(horizon=86400),
        make_prediction(horizon=1800),
        make_prediction(horizon=3600),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    points = result["sensors"][0]["timeline_points"]

    assert [point["horizon_seconds"] for point in points] == [
        1800,
        3600,
        86400,
    ]


def test_multiple_sensors():
    predictions = [
        make_prediction(sensor="SM-01"),
        make_prediction(sensor="SM-02"),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    assert result["sensor_timeline_count"] == 2

    assert result["zone_count"] == 1


def test_multiple_zones():
    predictions = [
        make_prediction(zone="ZONE-A"),
        make_prediction(zone="ZONE-B"),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    assert result["zone_count"] == 2

    assert result["sensor_timeline_count"] == 2


def test_competing_models():
    predictions = [
        make_prediction(
            model="model-a",
            value=0.45,
        ),
        make_prediction(
            model="model-b",
            value=0.48,
        ),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    point = result["sensors"][0]["timeline_points"][0]

    assert result["status"] == "MODEL_SELECTION_REQUIRED"

    assert point["status"] == "MULTIPLE_MODEL_CANDIDATES"

    assert point["candidate_count"] == 2

    assert point["predicted_value"] is None

    assert point["selected_model_id"] is None


def test_partial_timeline():
    predictions = [
        make_prediction(
            horizon=1800,
            model="model-a",
        ),
        make_prediction(
            horizon=3600,
            model="model-a",
        ),
        make_prediction(
            horizon=3600,
            model="model-b",
        ),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    assert result["status"] == "PARTIAL_TIMELINE"

    assert result["available_timeline_point_count"] == 1

    assert result["competing_timeline_point_count"] == 1

    assert result["maximum_available_horizon_seconds"] == 1800


def test_shared_zone_horizons():
    predictions = [
        make_prediction(
            sensor="SM-01",
            horizon=3600,
        ),
        make_prediction(
            sensor="SM-01",
            horizon=86400,
        ),
        make_prediction(
            sensor="SM-02",
            horizon=3600,
        ),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    zone = result["zones"][0]

    assert zone["shared_horizons_seconds"] == [3600]

    assert zone["available_horizons_seconds"] == [3600, 86400]

    assert zone["maximum_shared_horizon_seconds"] == 3600


def test_no_shared_zone_horizon():
    predictions = [
        make_prediction(
            sensor="SM-01",
            horizon=3600,
        ),
        make_prediction(
            sensor="SM-02",
            horizon=86400,
        ),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    zone = result["zones"][0]

    assert zone["shared_horizons_seconds"] == []

    assert zone["maximum_shared_horizon_seconds"] is None


def test_original_prediction_preserved():
    prediction = make_prediction()

    result = build_operational_forecast_timeline(make_report([prediction]))

    point = result["sensors"][0]["timeline_points"][0]

    assert point["candidates"][0] == prediction

    assert point["selected_prediction_id"] == prediction["prediction_id"]


def test_zero_value_preserved():
    result = build_operational_forecast_timeline(make_report([make_prediction(value=0.0)]))

    point = result["sensors"][0]["timeline_points"][0]

    assert point["predicted_value"] == 0.0


def test_checksum_tampering_rejected():
    report = make_report([make_prediction()])

    report["predictions"][0]["predicted_value"] = 0.95

    with pytest.raises(
        ValueError,
        match="checksum mismatch",
    ):
        build_operational_forecast_timeline(report)


def test_source_mismatch_rejected():
    prediction = make_prediction()

    prediction["source_origin"] = "SYNTHETIC"

    report = make_report([prediction])

    with pytest.raises(
        ValueError,
        match="source origin mismatch",
    ):
        build_operational_forecast_timeline(report)


def test_snapshot_mismatch_rejected():
    prediction = make_prediction()

    prediction["snapshot_sha256"] = "f" * 64

    report = make_report([prediction])

    with pytest.raises(
        ValueError,
        match="snapshot mismatch",
    ):
        build_operational_forecast_timeline(report)


def test_incorrect_target_rejected():
    prediction = make_prediction()

    prediction["target_at"] = (ORIGIN + timedelta(hours=5)).isoformat()

    report = make_report([prediction])

    with pytest.raises(
        ValueError,
        match="target timestamp mismatch",
    ):
        build_operational_forecast_timeline(report)


def test_duplicate_prediction_rejected():
    prediction = make_prediction()

    report = make_report(
        [
            prediction,
            deepcopy(prediction),
        ]
    )

    with pytest.raises(
        ValueError,
        match="Duplicate prediction",
    ):
        build_operational_forecast_timeline(report)


def test_conflicting_sensor_contract():
    predictions = [
        make_prediction(
            horizon=3600,
        ),
        make_prediction(
            horizon=86400,
            unit="percent",
        ),
    ]

    with pytest.raises(
        ValueError,
        match="Conflicting sensor forecast contracts",
    ):
        build_operational_forecast_timeline(make_report(predictions))


def test_requested_horizon_mismatch():
    report = make_report([make_prediction(horizon=3600)])

    report["requested_horizon_seconds"] = 86400

    seal_report(report)

    with pytest.raises(
        ValueError,
        match="requested horizon mismatch",
    ):
        build_operational_forecast_timeline(report)


def test_prediction_count_mismatch():
    report = make_report([make_prediction()])

    report["prediction_count"] = 100

    seal_report(report)

    with pytest.raises(
        ValueError,
        match="Prediction count mismatch",
    ):
        build_operational_forecast_timeline(report)


def test_no_interpolation():
    predictions = [
        make_prediction(horizon=3600),
        make_prediction(horizon=86400),
    ]

    result = build_operational_forecast_timeline(make_report(predictions))

    assert result["timeline_point_count"] == 2

    assert result["interpolation_performed"] is False

    assert result["continuous_coverage_verified"] is False


def test_no_automatic_learning():
    result = build_operational_forecast_timeline(make_report([make_prediction()]))

    assert result["automatic_learning_performed"] is False

    point = result["sensors"][0]["timeline_points"][0]

    assert point["reconciliation_status"] == "AWAITING_ACTUAL"


def test_no_production_approval():
    report = build_operational_forecast_timeline(make_report([make_prediction()]))

    assert report["production_approval"] is False

    assert report["landslide_predictions_generated"] is False

    assert report["automatic_warning_authorized"] is False


def test_parent_report_unchanged():
    report = make_report([make_prediction()])

    original = deepcopy(report)

    build_operational_forecast_timeline(report)

    assert report == original


def test_deterministic_timeline():
    report = make_report([make_prediction()])

    first = build_operational_forecast_timeline(report)

    second = build_operational_forecast_timeline(report)

    assert first == second


def test_timeline_integrity():
    result = build_operational_forecast_timeline(make_report([make_prediction()]))

    checksum = result.pop("timeline_sha256")

    assert canonical_sha256(result) == checksum


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (60, "1m"),
        (1800, "30m"),
        (3600, "1h"),
        (5400, "1h 30m"),
        (86400, "1d"),
        (604800, "7d"),
        (2592000, "30d"),
    ],
)
def test_readable_horizon(
    seconds,
    expected,
):
    assert describe_horizon(seconds) == expected
