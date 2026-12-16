
"""Tests for absolute and residual C3 forecasting."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from sklearn.dummy import DummyRegressor
from sklearn.pipeline import Pipeline

from components.c3_forecasting.baseline_forecasting import (
    ForecastStatus,
)
from components.c3_forecasting.ml_config import (
    MLConfig,
    is_residual_model,
    load_ml_config,
)
from components.c3_forecasting.ml_demo_data import (
    generate_demo_dataset,
)
from components.c3_forecasting.ml_forecasting import (
    MLForecaster,
    build_feature_matrix,
    build_training_targets,
    reconstruct_prediction,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)

CONFIG_PATH = Path(
    "components/c3_forecasting/"
    "ml_residual_config.json"
)


@pytest.fixture(scope="module")
def examples():

    return generate_demo_dataset(
        number_of_origins=120,
        random_seed=42,
    ).examples


@pytest.fixture(scope="module")
def forecaster():

    config = load_ml_config(
        CONFIG_PATH
    ).model_dump()

    config.update({
        "minimum_training_examples": 20,
        "minimum_training_origins": 20,
        "random_forest_estimators": 10,
        "gradient_boosting_iterations": 10,
    })

    return MLForecaster(
        registry=SensorRegistry(),
        config=MLConfig.model_validate(config),
    )


@pytest.fixture(scope="module")
def residual_model(forecaster, examples):

    return forecaster.fit(
        "residual_ridge",
        examples,
    )


def test_original_configuration_unchanged():

    config = load_ml_config()

    assert len(config.enabled_models) == 3

    assert not any(
        is_residual_model(name)
        for name in config.enabled_models
    )


def test_residual_configuration():

    config = load_ml_config(CONFIG_PATH)

    assert len(config.enabled_models) == 6

    assert config.ml_version == "1.1.0"


@pytest.mark.parametrize(
    "name",
    [
        "residual_ridge",
        "residual_random_forest",
        "residual_hist_gradient_boosting",
    ],
)
def test_residual_model_identification(name):

    assert is_residual_model(name)


@pytest.mark.parametrize(
    "name",
    [
        "ridge",
        "random_forest",
        "hist_gradient_boosting",
    ],
)
def test_absolute_model_identification(name):

    assert not is_residual_model(name)


def test_absolute_training_targets(examples):

    actual = build_training_targets(
        "ridge",
        examples,
    )

    expected = [
        item.target_value
        for item in examples
    ]

    np.testing.assert_allclose(
        actual,
        expected,
    )


def test_residual_training_targets(examples):

    actual = build_training_targets(
        "residual_ridge",
        examples,
    )

    expected = [
        item.target_value
        - item.features["sensor__latest_value"]
        for item in examples
    ]

    np.testing.assert_allclose(
        actual,
        expected,
    )


def test_residual_target_missing_latest(examples):

    original = examples[0]

    modified = replace(
        original,
        features={
            **original.features,
            "sensor__latest_value": None,
        },
    )

    with pytest.raises(
        ValueError,
        match="requires a latest value",
    ):
        build_training_targets(
            "residual_ridge",
            [modified],
        )


def test_residual_positive_reconstruction():

    result = reconstruct_prediction(
        "residual_ridge",
        0.02,
        0.35,
    )

    assert result == pytest.approx(0.37)


def test_residual_negative_reconstruction():

    result = reconstruct_prediction(
        "residual_ridge",
        -0.02,
        0.35,
    )

    assert result == pytest.approx(0.33)


def test_zero_residual_equals_persistence():

    result = reconstruct_prediction(
        "residual_ridge",
        0.0,
        0.35,
    )

    assert result == pytest.approx(0.35)


def test_absolute_reconstruction_unchanged():

    result = reconstruct_prediction(
        "ridge",
        0.40,
        0.35,
    )

    assert result == pytest.approx(0.40)


@pytest.mark.parametrize(
    "name",
    [
        "residual_ridge",
        "residual_random_forest",
        "residual_hist_gradient_boosting",
    ],
)
def test_residual_algorithm_can_train(
    forecaster,
    examples,
    name,
):

    model = forecaster.fit(
        name,
        examples,
    )

    assert model.model_name == name

    prediction = forecaster.predict(
        model,
        features=examples[-1].features,
        group=model.group,
    )

    assert prediction.is_available

    assert 0 <= prediction.predicted_value <= 1


def test_prediction_matches_estimator_residual(
    forecaster,
    residual_model,
    examples,
):

    features = examples[-1].features

    matrix = build_feature_matrix(
        [features],
        residual_model.feature_columns,
    )

    delta = float(
        residual_model.estimator.predict(matrix)[0]
    )

    expected = (
        features["sensor__latest_value"] + delta
    )

    prediction = forecaster.predict(
        residual_model,
        features=features,
        group=residual_model.group,
    )

    assert prediction.raw_predicted_value == (
        pytest.approx(expected)
    )


def constant_residual_model(
    model,
    residual,
):

    column_count = len(
        model.feature_columns
    )

    estimator = Pipeline([
        (
            "model",
            DummyRegressor(
                strategy="constant",
                constant=residual,
            ),
        ),
    ])

    estimator.fit(
        np.zeros((2, column_count)),
        np.zeros(2),
    )

    return replace(
        model,
        estimator=estimator,
    )


def test_positive_residual_clipped_after_reconstruction(
    forecaster,
    residual_model,
    examples,
):

    model = constant_residual_model(
        residual_model,
        0.5,
    )

    features = {
        **examples[0].features,
        "sensor__latest_value": 0.8,
    }

    prediction = forecaster.predict(
        model,
        features=features,
        group=model.group,
    )

    assert prediction.raw_predicted_value == (
        pytest.approx(1.3)
    )

    assert prediction.predicted_value == 1.0

    assert prediction.was_clipped


def test_negative_residual_clipped_after_reconstruction(
    forecaster,
    residual_model,
    examples,
):

    model = constant_residual_model(
        residual_model,
        -0.5,
    )

    features = {
        **examples[0].features,
        "sensor__latest_value": 0.2,
    }

    prediction = forecaster.predict(
        model,
        features=features,
        group=model.group,
    )

    assert prediction.raw_predicted_value == (
        pytest.approx(-0.3)
    )

    assert prediction.predicted_value == 0.0

    assert prediction.was_clipped


def test_residual_outside_bounds_without_clipping(
    forecaster,
    residual_model,
    examples,
):

    model = constant_residual_model(
        residual_model,
        0.5,
    )

    model = replace(
        model,
        config=model.config.model_copy(
            update={
                "clip_to_family_bounds": False
            }
        ),
    )

    features = {
        **examples[0].features,
        "sensor__latest_value": 0.8,
    }

    prediction = forecaster.predict(
        model,
        features=features,
        group=model.group,
    )

    assert not prediction.is_available

    assert prediction.status == (
        ForecastStatus.INVALID_INPUT
    )


def test_stale_measurement_rejected(
    forecaster,
    residual_model,
    examples,
):

    features = {
        **examples[0].features,
        "sensor__latest_value_age_seconds": 7200,
    }

    prediction = forecaster.predict(
        residual_model,
        features=features,
        group=residual_model.group,
    )

    assert prediction.status == (
        ForecastStatus.STALE_DATA
    )


def test_missing_latest_measurement_rejected(
    forecaster,
    residual_model,
    examples,
):

    features = {
        **examples[0].features,
        "sensor__latest_value": None,
    }

    prediction = forecaster.predict(
        residual_model,
        features=features,
        group=residual_model.group,
    )

    assert not prediction.is_available


def test_missing_latest_evidence_rejected(
    forecaster,
    residual_model,
    examples,
):

    features = {
        **examples[0].features,
        "sensor__latest_evidence_missing": 1,
    }

    prediction = forecaster.predict(
        residual_model,
        features=features,
        group=residual_model.group,
    )

    assert not prediction.is_available


def test_horizon_mismatch_rejected(
    forecaster,
    residual_model,
    examples,
):

    features = {
        **examples[0].features,
        "horizon_seconds": 7200,
    }

    prediction = forecaster.predict(
        residual_model,
        features=features,
        group=residual_model.group,
    )

    assert prediction.status == (
        ForecastStatus.INVALID_INPUT
    )


def test_group_mismatch_rejected(
    forecaster,
    residual_model,
    examples,
):

    group = replace(
        residual_model.group,
        zone_id="OTHER-ZONE",
    )

    prediction = forecaster.predict(
        residual_model,
        features=examples[0].features,
        group=group,
    )

    assert prediction.status == (
        ForecastStatus.INVALID_INPUT
    )


def test_residual_requires_enabled_model(examples):

    forecaster = MLForecaster(
        registry=SensorRegistry(),
    )

    with pytest.raises(
        ValueError,
        match="not enabled",
    ):
        forecaster.fit(
            "residual_ridge",
            examples,
        )


def test_training_target_does_not_modify_original(
    examples,
):

    before = [
        item.target_value
        for item in examples
    ]

    build_training_targets(
        "residual_ridge",
        examples,
    )

    after = [
        item.target_value
        for item in examples
    ]

    assert before == after
