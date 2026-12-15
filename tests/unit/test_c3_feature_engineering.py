
"""Tests for GeoNex C3 environmental feature engineering."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.feature_config import (
    FeatureConfig,
    load_feature_config,
)
from components.c3_forecasting.feature_engineering import (
    EnvironmentalFeatureEngineer,
    NormalizedPoint,
    calculate_trend,
)
from components.c3_forecasting.golden_reader import (
    GoldenRowParser,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalTimelineBuilder,
)
from shared.enums import SourceOrigin


ORIGIN = datetime(
    2026, 12, 15, 10, 0,
    tzinfo=UTC,
)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def make_registry(
    *,
    family="soil_moisture",
    unit="%",
    enabled=True,
    registered=True,
):

    data = load_sensor_registry().model_dump()

    data["sensors"] = (
        [
            {
                "zone_id": "Z01",
                "sensor_instance_id": "SENSOR-001",
                "device_id": "DEVICE-001",
                "family": family,
                "input_unit": unit,
                "enabled": enabled,
                "calibration_version": "test-v1",
            }
        ]
        if registered
        else []
    )

    return SensorRegistry(
        SensorRegistryConfig.model_validate(data)
    )


def make_record(
    number,
    minute_offset,
    value,
    *,
    unit="%",
    credibility="CLEAN",
    source=SOURCE,
):

    observed_at = (
        ORIGIN
        + timedelta(minutes=minute_offset)
    )

    available_at = (
        observed_at
        + timedelta(seconds=5)
    )

    stored_at = (
        available_at
        + timedelta(seconds=5)
    )

    row = {
        "event_id": f"G:feature-{number}",
        "schema_version": "1.0",
        "component": "GOLDEN",
        "event_type": "OBSERVATION",
        "zone_id": "Z01",
        "device_id": "DEVICE-001",
        "observation_id": f"OBS-{number}",
        "source_origin": source.value,
        "correlation_id": f"CORR-{number}",
        "stored_at": stored_at,
        "occurred_at": available_at,
        "payload": {
            "golden_observation_id": (
                f"feature-{number}"
            ),
            "sensor_instance_id": "SENSOR-001",
            "observed_at": (
                observed_at.isoformat()
            ),
            "available_at": (
                available_at.isoformat()
            ),
            "value": value,
            "unit": unit,
            "recovery_provenance": "DIRECT",
            "trust_label": "TRUSTED",
            "credibility_label": credibility,
            "quality_score": 0.95,
            "is_estimated": False,
            "c4_assessment_id": f"C4-{number}",
            "c1_assessment_id": f"C1-{number}",
            "c2_recovery_event_id": None,
        },
    }

    return GoldenRowParser().parse(row)


def transform(
    records,
    *,
    registry=None,
    config=None,
    origins=None,
):

    timeline = HistoricalTimelineBuilder().build(
        records,
        forecast_origin=ORIGIN,
        source_origins=(
            [SOURCE]
            if origins is None
            else origins
        ),
    )

    engineer = EnvironmentalFeatureEngineer(
        registry=(
            registry
            if registry is not None
            else make_registry()
        ),
        config=config,
    )

    return engineer.transform(timeline)


def sample_records():

    return [
        make_record(1, -30, 50.0),
        make_record(2, -20, 60.0),
        make_record(3, -10, 70.0),
    ]


def test_default_feature_config():

    config = load_feature_config()

    assert config.feature_version == "1.0.0"

    assert len(
        config.rolling_windows_seconds
    ) == 10


def test_invalid_window():

    data = load_feature_config().model_dump()

    data["rolling_windows_seconds"] = [0, 300]

    with pytest.raises(ValidationError):

        FeatureConfig.model_validate(data)


def test_duplicate_windows():

    data = load_feature_config().model_dump()

    data["rolling_windows_seconds"] = [300, 300]

    with pytest.raises(ValidationError):

        FeatureConfig.model_validate(data)


def test_generate_feature_row():

    result = transform(sample_records())

    assert result.total_rows == 1

    assert result.total_issues == 0


def test_latest_normalized_value():

    result = transform(sample_records())

    assert result.rows[0].features[
        "latest_value"
    ] == pytest.approx(0.70)


def test_previous_normalized_value():

    result = transform(sample_records())

    assert result.rows[0].features[
        "previous_value"
    ] == pytest.approx(0.60)


def test_value_change():

    result = transform(sample_records())

    assert result.rows[0].features[
        "value_change"
    ] == pytest.approx(0.10)


def test_change_per_hour():

    result = transform(sample_records())

    assert result.rows[0].features[
        "change_per_hour"
    ] == pytest.approx(0.60)


def test_measurement_age():

    result = transform(sample_records())

    assert result.rows[0].features[
        "latest_value_age_seconds"
    ] == 600.0


def test_rolling_mean():

    result = transform(sample_records())

    assert result.rows[0].features[
        "w3600s_mean"
    ] == pytest.approx(0.60)


def test_rolling_standard_deviation():

    result = transform(sample_records())

    assert result.rows[0].features[
        "w3600s_std"
    ] == pytest.approx(
        0.08164965809
    )


def test_rolling_minimum():

    result = transform(sample_records())

    assert result.rows[0].features[
        "w3600s_min"
    ] == pytest.approx(0.50)


def test_rolling_maximum():

    result = transform(sample_records())

    assert result.rows[0].features[
        "w3600s_max"
    ] == pytest.approx(0.70)


def test_rolling_trend():

    result = transform(sample_records())

    assert result.rows[0].features[
        "w3600s_trend_per_hour"
    ] == pytest.approx(0.60)


def test_empty_window_is_not_zero():

    result = transform(sample_records())

    features = result.rows[0].features

    assert features["w300s_mean"] is None

    assert features[
        "w300s_eligible_count"
    ] == 0


def test_window_boundary():

    records = [
        make_record(1, -60, 50.0),
        make_record(2, -30, 70.0),
    ]

    result = transform(records)

    assert result.rows[0].features[
        "w3600s_eligible_count"
    ] == 1


def test_insufficient_statistics():

    result = transform(
        [make_record(1, -10, 50.0)]
    )

    features = result.rows[0].features

    assert features["w3600s_mean"] is None

    assert features["w3600s_std"] is None


def test_anomaly_excluded():

    records = [
        make_record(1, -30, 50.0),
        make_record(
            2,
            -10,
            99.0,
            credibility="ANOMALY",
        ),
    ]

    result = transform(records)

    features = result.rows[0].features

    assert features[
        "latest_value"
    ] == pytest.approx(0.50)

    assert features[
        "degraded_evidence_count"
    ] == 1

    assert features[
        "latest_evidence_missing"
    ] == 1


def test_all_values_degraded():

    records = [
        make_record(
            1,
            -30,
            50.0,
            credibility="ANOMALY",
        )
    ]

    result = transform(records)

    features = result.rows[0].features

    assert features["latest_value"] is None

    assert features["has_eligible_value"] == 0


def test_wrong_unit_preserved_as_issue():

    result = transform(
        [
            make_record(
                1,
                -10,
                50.0,
                unit="fraction",
            )
        ]
    )

    assert result.total_issues == 1

    assert result.rows[0].features[
        "latest_value"
    ] is None


def test_invalid_normalized_value():

    result = transform(
        [make_record(1, -10, 150.0)]
    )

    assert result.total_issues == 1

    assert result.rows[0].features[
        "latest_value"
    ] is None


def test_unknown_sensor():

    result = transform(
        sample_records(),
        registry=make_registry(
            registered=False
        ),
    )

    assert result.total_rows == 0

    assert result.total_issues == 1


def test_disabled_sensor():

    result = transform(
        sample_records(),
        registry=make_registry(
            enabled=False
        ),
    )

    assert result.total_rows == 0

    assert result.total_issues == 1


def test_future_observation_excluded():

    records = sample_records()

    records.append(
        make_record(4, 10, 99.0)
    )

    result = transform(records)

    assert result.rows[0].features[
        "latest_value"
    ] == pytest.approx(0.70)


def test_temporal_features():

    result = transform(sample_records())

    features = result.rows[0].features

    assert features["hour"] == 15.5

    assert features["month"] == 12

    assert -1 <= features["hour_sin"] <= 1

    assert -1 <= features["hour_cos"] <= 1


def test_quality_features():

    result = transform(sample_records())

    features = result.rows[0].features

    assert features[
        "eligible_evidence_count"
    ] == 3

    assert features[
        "mean_eligible_quality"
    ] == pytest.approx(0.95)


def test_rainfall_reported_amount_sum():

    registry = make_registry(
        family="rainfall_amount",
        unit="mm",
    )

    records = [
        make_record(1, -30, 5.0, unit="mm"),
        make_record(2, -20, 8.0, unit="mm"),
        make_record(3, -10, 3.0, unit="mm"),
    ]

    result = transform(
        records,
        registry=registry,
    )

    assert result.rows[0].features[
        "w3600s_reported_amount_sum"
    ] == pytest.approx(16.0)


def test_rate_not_summed_as_rainfall():

    registry = make_registry(
        family="rainfall_intensity",
        unit="mm/h",
    )

    result = transform(
        [
            make_record(
                1,
                -10,
                20.0,
                unit="mm/h",
            )
        ],
        registry=registry,
    )

    assert (
        "w3600s_reported_amount_sum"
        not in result.rows[0].features
    )


def test_feature_provenance():

    result = transform(sample_records())

    row = result.rows[0]

    assert row.input_event_ids == (
        "G:feature-1",
        "G:feature-2",
        "G:feature-3",
    )

    assert row.registry_version == "1.0.0"

    assert row.calibration_version == "test-v1"


def test_source_separation():

    records = [
        make_record(1, -30, 50.0),

        make_record(
            2,
            -20,
            90.0,
            source=SourceOrigin.SYNTHETIC,
        ),
    ]

    result = transform(
        records,
        origins=[
            SOURCE,
            SourceOrigin.SYNTHETIC,
        ],
    )

    assert result.total_rows == 2

    assert {
        row.source_origin
        for row in result.rows
    } == {
        SOURCE,
        SourceOrigin.SYNTHETIC,
    }


def test_empty_timeline():

    result = transform([])

    assert result.total_rows == 0

    assert result.total_issues == 0


def test_custom_windows():

    data = load_feature_config().model_dump()

    data["rolling_windows_seconds"] = [1200]

    config = FeatureConfig.model_validate(data)

    result = transform(
        sample_records(),
        config=config,
    )

    features = result.rows[0].features

    assert "w1200s_mean" in features

    assert "w3600s_mean" not in features


def test_disable_temporal_features():

    data = load_feature_config().model_dump()

    data["include_temporal_features"] = False

    config = FeatureConfig.model_validate(data)

    result = transform(
        sample_records(),
        config=config,
    )

    assert "hour_sin" not in result.rows[0].features


def test_disable_rolling_features():

    data = load_feature_config().model_dump()

    data["include_rolling_features"] = False

    config = FeatureConfig.model_validate(data)

    result = transform(
        sample_records(),
        config=config,
    )

    assert "w3600s_mean" not in result.rows[0].features


def test_trend_with_insufficient_points():

    points = [
        NormalizedPoint(
            event_id="G:1",
            observed_at=ORIGIN,
            value=0.5,
            is_missing=False,
            is_estimated=False,
            quality_score=0.95,
        )
    ]

    assert calculate_trend(
        points,
        minimum_points=3,
    ) is None
