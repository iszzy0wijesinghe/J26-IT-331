
"""Tests for GeoNex C3 baseline forecasting and evaluation."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.baseline_config import (
    BaselineConfig,
    load_baseline_config,
)
from components.c3_forecasting.baseline_evaluator import (
    BaselineEvaluator,
)
from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
    ForecastStatus,
)
from components.c3_forecasting.dataset_builder import (
    TrainingExample,
)
from components.c3_forecasting.forecast_metrics import (
    calculate_forecast_metrics,
    calculate_mae_improvement,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)
from shared.enums import SourceOrigin


ORIGIN = datetime(
    2026, 1, 1, 8, 0,
    tzinfo=UTC,
)


def make_features(**overrides):

    features = {
        "latest_value": 0.60,
        "latest_value_age_seconds": 0.0,
        "latest_evidence_missing": 0,
        "change_per_hour": 0.10,
        "eligible_time_gap_seconds": 600.0,
        "eligible_evidence_count": 3,
        "w3600s_mean": 0.55,
    }

    features.update(overrides)

    return features


def make_forecaster(**overrides):

    data = load_baseline_config().model_dump()

    data.update(overrides)

    config = BaselineConfig.model_validate(
        data
    )

    return BaselineForecaster(
        registry=SensorRegistry(),
        config=config,
    )


def predict(
    model="persistence",
    *,
    features=None,
    horizon=3600,
    family="soil_moisture",
    forecaster=None,
):

    engine = (
        forecaster
        if forecaster is not None
        else make_forecaster()
    )

    return engine.predict(
        model,

        features=(
            make_features()
            if features is None
            else features
        ),

        family=family,

        horizon_seconds=horizon,
    )


def make_example(
    index=0,
    *,
    horizon=3600,
    actual=0.70,
    zone="TEST-Z01",
    feature_overrides=None,
):

    origin = (
        ORIGIN + timedelta(hours=index * 2)
    )

    target = (
        origin + timedelta(seconds=horizon)
    )

    available = (
        target + timedelta(seconds=5)
    )

    stored = (
        available + timedelta(seconds=5)
    )

    features = make_features(
        **(feature_overrides or {})
    )

    features = {
        f"sensor__{name}": value
        for name, value in features.items()
    }

    features["horizon_seconds"] = horizon

    return TrainingExample(
        zone_id=zone,
        sensor_instance_id="SM-TEST-001",
        family="soil_moisture",
        canonical_unit="fraction",
        source_origin=SourceOrigin.SYNTHETIC,
        forecast_origin=origin,
        target_at=target,
        target_available_at=available,
        target_stored_at=stored,
        horizon_seconds=horizon,
        features=features,
        target_value=actual,
        input_event_ids=(f"INPUT:{index}",),
        target_event_id=f"TARGET:{index}:{horizon}",
        dataset_version="1.0.0",
        feature_version="1.0.0",
        registry_version="1.0.0",
        calibration_version="test-v1",
        cross_sensor_version=None,
    )


def test_default_configuration():

    config = load_baseline_config()

    assert len(config.enabled_models) == 3


def test_empty_model_configuration():

    with pytest.raises(ValidationError):

        make_forecaster(
            enabled_models=[]
        )


def test_duplicate_model_configuration():

    with pytest.raises(ValidationError):

        make_forecaster(
            enabled_models=[
                "persistence",
                "persistence",
            ]
        )


def test_persistence_prediction():

    result = predict()

    assert result.is_available

    assert result.predicted_value == (
        pytest.approx(0.60)
    )


def test_linear_trend_prediction():

    result = predict(
        "linear_trend"
    )

    assert result.predicted_value == (
        pytest.approx(0.70)
    )


def test_linear_trend_accounts_for_age():

    result = predict(
        "linear_trend",
        features=make_features(
            latest_value_age_seconds=1800,
        ),
    )

    assert result.predicted_value == (
        pytest.approx(0.75)
    )


def test_rolling_mean_prediction():

    result = predict("rolling_mean")

    assert result.predicted_value == (
        pytest.approx(0.55)
    )


def test_missing_latest_measurement():

    result = predict(
        features=make_features(
            latest_value=None,
        )
    )

    assert result.status == (
        ForecastStatus.INSUFFICIENT_DATA
    )

    assert result.predicted_value is None


def test_stale_measurement():

    result = predict(
        features=make_features(
            latest_value_age_seconds=7200,
        )
    )

    assert result.status == (
        ForecastStatus.STALE_DATA
    )


def test_degraded_latest_evidence():

    result = predict(
        features=make_features(
            latest_evidence_missing=1,
        )
    )

    assert not result.is_available


def test_zero_measurement():

    result = predict(
        features=make_features(
            latest_value=0.0,
        )
    )

    assert result.predicted_value == 0.0


def test_negative_measurement_age():

    result = predict(
        features=make_features(
            latest_value_age_seconds=-1,
        )
    )

    assert result.status == (
        ForecastStatus.INVALID_INPUT
    )


def test_invalid_latest_measurement():

    result = predict(
        features=make_features(
            latest_value=1.5,
        )
    )

    assert result.status == (
        ForecastStatus.INVALID_INPUT
    )


def test_trend_horizon_limit():

    result = predict(
        "linear_trend",
        horizon=86400,
    )

    assert result.status == (
        ForecastStatus.UNSUPPORTED_HORIZON
    )


def test_insufficient_trend_history():

    result = predict(
        "linear_trend",
        features=make_features(
            eligible_evidence_count=1,
        ),
    )

    assert result.status == (
        ForecastStatus.INSUFFICIENT_DATA
    )


def test_invalid_trend_time_gap():

    result = predict(
        "linear_trend",
        features=make_features(
            eligible_time_gap_seconds=0,
        ),
    )

    assert not result.is_available


def test_missing_rolling_mean():

    result = predict(
        "rolling_mean",
        features=make_features(
            w3600s_mean=None,
        ),
    )

    assert not result.is_available


def test_upper_bound_clipping():

    result = predict(
        "linear_trend",
        features=make_features(
            latest_value=0.95,
            change_per_hour=0.20,
        ),
    )

    assert result.predicted_value == 1.0

    assert result.was_clipped

    assert result.raw_predicted_value == (
        pytest.approx(1.15)
    )


def test_lower_bound_clipping():

    result = predict(
        "linear_trend",
        features=make_features(
            latest_value=0.05,
            change_per_hour=-0.20,
        ),
    )

    assert result.predicted_value == 0.0

    assert result.was_clipped


def test_clipping_disabled():

    result = predict(
        "linear_trend",

        features=make_features(
            latest_value=0.95,
            change_per_hour=0.20,
        ),

        forecaster=make_forecaster(
            clip_to_family_bounds=False,
        ),
    )

    assert result.status == (
        ForecastStatus.INVALID_INPUT
    )


def test_interval_total_not_forecast():

    result = predict(
        family="rainfall_amount"
    )

    assert not result.is_available


def test_invalid_prediction_horizon():

    with pytest.raises(ValueError):

        predict(horizon=0)


def test_disabled_model():

    with pytest.raises(ValueError):

        predict(
            "linear_trend",

            forecaster=make_forecaster(
                enabled_models=["persistence"],
            ),
        )


def test_predict_all():

    results = make_forecaster().predict_all(
        features=make_features(),
        family="soil_moisture",
        horizon_seconds=3600,
    )

    assert len(results) == 3


def test_perfect_forecast_metrics():

    metrics = calculate_forecast_metrics(
        [0.50, 0.60],
        [0.50, 0.60],
    )

    assert metrics.mae == 0.0

    assert metrics.rmse == 0.0

    assert metrics.bias == 0.0

    assert metrics.coverage == 1.0


def test_mae_calculation():

    metrics = calculate_forecast_metrics(
        [1.0, 2.0, 3.0],
        [2.0, 2.0, 1.0],
    )

    assert metrics.mae == pytest.approx(1.0)


def test_rmse_calculation():

    metrics = calculate_forecast_metrics(
        [1.0, 2.0],
        [2.0, 4.0],
    )

    assert metrics.rmse == pytest.approx(
        2.5 ** 0.5
    )


def test_bias_calculation():

    metrics = calculate_forecast_metrics(
        [1.0, 2.0],
        [2.0, 3.0],
    )

    assert metrics.bias == pytest.approx(1.0)


def test_partial_forecast_coverage():

    metrics = calculate_forecast_metrics(
        [1.0, 2.0, 3.0],
        [1.0, None, 4.0],
    )

    assert metrics.evaluated_examples == 2

    assert metrics.unavailable_examples == 1

    assert metrics.coverage == (
        pytest.approx(2 / 3)
    )

    assert metrics.mae == pytest.approx(0.5)


def test_all_predictions_unavailable():

    metrics = calculate_forecast_metrics(
        [1.0, 2.0],
        [None, None],
    )

    assert metrics.coverage == 0.0

    assert metrics.mae is None


def test_empty_metric_input():

    metrics = calculate_forecast_metrics(
        [],
        [],
    )

    assert metrics.coverage is None


def test_metric_length_mismatch():

    with pytest.raises(ValueError):

        calculate_forecast_metrics(
            [1.0, 2.0],
            [1.0],
        )


def test_non_finite_target():

    with pytest.raises(ValueError):

        calculate_forecast_metrics(
            [float("nan")],
            [1.0],
        )


def test_non_finite_prediction():

    with pytest.raises(ValueError):

        calculate_forecast_metrics(
            [1.0],
            [float("inf")],
        )


def test_positive_model_improvement():

    result = calculate_mae_improvement(
        0.10,
        0.05,
    )

    assert result == pytest.approx(50.0)


def test_negative_model_improvement():

    result = calculate_mae_improvement(
        0.10,
        0.15,
    )

    assert result == pytest.approx(-50.0)


def test_zero_baseline_error():

    assert calculate_mae_improvement(
        0.0,
        0.0,
    ) is None


def test_evaluate_all_baselines():

    result = BaselineEvaluator(
        make_forecaster()
    ).evaluate(
        [make_example()]
    )

    assert result.total_predictions == 3

    assert len(result.evaluations) == 3


def test_trend_improvement():

    result = BaselineEvaluator(
        make_forecaster()
    ).evaluate(
        [make_example()]
    )

    trend = next(
        item
        for item in result.evaluations
        if item.model_name == "linear_trend"
    )

    assert trend.metrics.mae == (
        pytest.approx(0.0)
    )

    assert (
        trend.improvement_over_persistence_percent
        == pytest.approx(100.0)
    )


def test_paired_comparison():

    examples = [
        make_example(0),

        make_example(
            1,
            feature_overrides={
                "change_per_hour": None,
            },
        ),
    ]

    result = BaselineEvaluator(
        make_forecaster()
    ).evaluate(examples)

    trend = next(
        item
        for item in result.evaluations
        if item.model_name == "linear_trend"
    )

    assert trend.paired_examples == 1

    assert trend.metrics.coverage == 0.5


def test_horizon_separation():

    result = BaselineEvaluator(
        make_forecaster()
    ).evaluate(
        [
            make_example(0, horizon=900),
            make_example(1, horizon=3600),
        ]
    )

    assert len(result.evaluations) == 6


def test_zone_separation():

    result = BaselineEvaluator(
        make_forecaster()
    ).evaluate(
        [
            make_example(0, zone="TEST-Z01"),
            make_example(1, zone="TEST-Z02"),
        ]
    )

    assert len(result.evaluations) == 6


def test_target_evidence_leakage():

    example = make_example()

    example = replace(
        example,

        input_event_ids=(
            example.target_event_id,
        ),
    )

    with pytest.raises(ValueError):

        BaselineEvaluator(
            make_forecaster()
        ).evaluate([example])


def test_duplicate_evaluation_example():

    example = make_example()

    with pytest.raises(ValueError):

        BaselineEvaluator(
            make_forecaster()
        ).evaluate(
            [example, example]
        )


def test_evaluation_registry_mismatch():

    example = replace(
        make_example(),
        registry_version="2.0.0",
    )

    with pytest.raises(ValueError):

        BaselineEvaluator(
            make_forecaster()
        ).evaluate([example])
