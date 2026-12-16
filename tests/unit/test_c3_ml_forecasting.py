
"""Tests for GeoNex C3 trainable forecasting models."""

from dataclasses import replace

import numpy as np
import pytest
from pydantic import ValidationError

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
    ForecastStatus,
)
from components.c3_forecasting.dataset_splitter import (
    ChronologicalDatasetSplitter,
)
from components.c3_forecasting.ml_config import (
    MLConfig,
    load_ml_config,
)
from components.c3_forecasting.ml_demo_data import (
    generate_demo_dataset,
)
from components.c3_forecasting.ml_forecasting import (
    MLForecaster,
    MLTrainingGroup,
    build_feature_matrix,
    select_feature_columns,
)
from components.c3_forecasting.ml_training_manager import (
    MLTrainingManager,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)
from shared.enums import SourceOrigin


def make_config(**overrides):

    data = load_ml_config().model_dump()

    data.update(
        {
            "minimum_training_examples": 10,

            "minimum_training_origins": 10,

            "minimum_validation_examples": 3,

            "minimum_validation_origins": 3,

            "random_forest_estimators": 10,

            "gradient_boosting_iterations": 15,

            "gradient_boosting_min_samples_leaf": 3,
        }
    )

    data.update(overrides)

    return MLConfig.model_validate(data)


@pytest.fixture(scope="module")
def dataset():

    return generate_demo_dataset(
        number_of_origins=120,
        random_seed=42,
    )


@pytest.fixture(scope="module")
def split(dataset):

    return (
        ChronologicalDatasetSplitter()
        .split(dataset)
    )


@pytest.fixture(scope="module")
def forecaster():

    return MLForecaster(
        registry=SensorRegistry(),
        config=make_config(),
    )


@pytest.fixture(scope="module")
def fitted_ridge(forecaster, split):

    return forecaster.fit(
        "ridge",
        split.train.examples,
    )


def test_default_configuration():

    config = load_ml_config()

    assert len(config.enabled_models) == 3


def test_duplicate_models_rejected():

    with pytest.raises(ValidationError):

        make_config(
            enabled_models=[
                "ridge",
                "ridge",
            ]
        )


def test_invalid_training_minimum():

    with pytest.raises(ValidationError):

        make_config(
            minimum_training_examples=1
        )


def test_demo_dataset_size(dataset):

    assert dataset.total_examples == 120

    assert (
        dataset.source_origin
        == SourceOrigin.SYNTHETIC
    )


def test_demo_reproducibility():

    first = generate_demo_dataset(10, 42)

    second = generate_demo_dataset(10, 42)

    assert first.examples == second.examples


def test_demo_targets_within_bounds(dataset):

    assert all(
        0.0 <= example.target_value <= 1.0
        for example in dataset.examples
    )


def test_feature_selection(split):

    columns = select_feature_columns(
        split.train.examples,
        minimum_non_null_fraction=0.1,
    )

    assert "sensor__latest_value" in columns

    assert "sensor__always_missing" not in columns

    assert len(columns) == 14


def test_invalid_feature_name(split):

    example = split.train.examples[0]

    features = dict(example.features)

    features["target_value"] = 0.75

    example = replace(
        example,
        features=features,
    )

    with pytest.raises(ValueError):

        select_feature_columns(
            [example],
            0.1,
        )


def test_matrix_missing_values():

    matrix = build_feature_matrix(
        [
            {
                "sensor__latest_value": 0.5,

                "sensor__optional": None,
            }
        ],
        (
            "sensor__latest_value",
            "sensor__optional",
        ),
    )

    assert matrix.shape == (1, 2)

    assert matrix[0, 0] == 0.5

    assert np.isnan(matrix[0, 1])


@pytest.mark.parametrize(
    "model_name",
    [
        "ridge",
        "random_forest",
        "hist_gradient_boosting",
    ],
)
def test_fit_and_predict(
    model_name,
    forecaster,
    split,
):

    model = forecaster.fit(
        model_name,
        split.train.examples,
    )

    example = split.validation.examples[0]

    result = forecaster.predict(
        model,

        features=example.features,

        group=MLTrainingGroup.from_example(
            example
        ),
    )

    assert result.is_available

    assert 0.0 <= result.predicted_value <= 1.0


def test_training_schema_preserved(
    fitted_ridge,
):

    assert (
        "sensor__always_missing"
        not in fitted_ridge.feature_columns
    )

    assert len(
        fitted_ridge.feature_columns
    ) == 14


def test_insufficient_training_data(
    forecaster,
    split,
):

    with pytest.raises(ValueError):

        forecaster.fit(
            "ridge",
            split.train.examples[:2],
        )


def test_mixed_training_groups(
    forecaster,
    split,
):

    examples = list(
        split.train.examples
    )

    examples[0] = replace(
        examples[0],
        zone_id="OTHER-ZONE",
    )

    with pytest.raises(ValueError):

        forecaster.fit(
            "ridge",
            examples,
        )


def test_duplicate_training_origin(
    forecaster,
    split,
):

    examples = list(
        split.train.examples
    )

    examples.append(examples[0])

    with pytest.raises(ValueError):

        forecaster.fit(
            "ridge",
            examples,
        )


def test_training_target_leakage(
    forecaster,
    split,
):

    examples = list(
        split.train.examples
    )

    examples[0] = replace(
        examples[0],

        input_event_ids=(
            examples[0].target_event_id,
        ),
    )

    with pytest.raises(ValueError):

        forecaster.fit(
            "ridge",
            examples,
        )


def test_wrong_prediction_group(
    forecaster,
    fitted_ridge,
    split,
):

    example = split.validation.examples[0]

    group = replace(
        MLTrainingGroup.from_example(
            example
        ),
        zone_id="OTHER-ZONE",
    )

    prediction = forecaster.predict(
        fitted_ridge,
        features=example.features,
        group=group,
    )

    assert (
        prediction.status
        == ForecastStatus.INVALID_INPUT
    )


def test_wrong_prediction_horizon(
    forecaster,
    fitted_ridge,
    split,
):

    example = split.validation.examples[0]

    features = dict(example.features)

    features["horizon_seconds"] = 3600

    result = forecaster.predict(
        fitted_ridge,

        features=features,

        group=MLTrainingGroup.from_example(
            example
        ),
    )

    assert not result.is_available


def test_stale_prediction_rejected(
    forecaster,
    fitted_ridge,
    split,
):

    example = split.validation.examples[0]

    features = dict(example.features)

    features[
        "sensor__latest_value_age_seconds"
    ] = 7200.0

    result = forecaster.predict(
        fitted_ridge,

        features=features,

        group=MLTrainingGroup.from_example(
            example
        ),
    )

    assert (
        result.status
        == ForecastStatus.STALE_DATA
    )


def test_missing_latest_value(
    forecaster,
    fitted_ridge,
    split,
):

    example = split.validation.examples[0]

    features = dict(example.features)

    features["sensor__latest_value"] = None

    result = forecaster.predict(
        fitted_ridge,

        features=features,

        group=MLTrainingGroup.from_example(
            example
        ),
    )

    assert not result.is_available


def test_missing_optional_feature(
    forecaster,
    fitted_ridge,
    split,
):

    example = split.validation.examples[0]

    features = dict(example.features)

    features[
        "context__humidity__mean"
    ] = None

    result = forecaster.predict(
        fitted_ridge,

        features=features,

        group=MLTrainingGroup.from_example(
            example
        ),
    )

    assert result.is_available


def test_invalid_training_target(
    forecaster,
    split,
):

    examples = list(
        split.train.examples
    )

    examples[0] = replace(
        examples[0],
        target_value=2.0,
    )

    with pytest.raises(ValueError):

        forecaster.fit(
            "ridge",
            examples,
        )


def test_imputer_fitted_on_training_only(
    fitted_ridge,
    split,
):

    index = (
        fitted_ridge.feature_columns.index(
            "sensor__latest_value"
        )
    )

    expected_median = np.median(
        [
            example.features[
                "sensor__latest_value"
            ]
            for example
            in split.train.examples
        ]
    )

    actual_median = (
        fitted_ridge.estimator
        .named_steps["imputer"]
        .statistics_[index]
    )

    assert actual_median == pytest.approx(
        expected_median
    )


def test_ml_training_manager(
    forecaster,
    split,
):

    manager = MLTrainingManager(
        forecaster=forecaster,

        baseline=BaselineForecaster(
            registry=forecaster.registry
        ),
    )

    result = manager.train(split)

    assert result.trained_models == 3

    assert len(result.groups) == 1

    assert result.production_approval is False


def test_training_summary(
    forecaster,
    split,
):

    manager = MLTrainingManager(
        forecaster=forecaster,

        baseline=BaselineForecaster(
            registry=forecaster.registry
        ),
    )

    summary = manager.train(
        split
    ).summary()

    assert summary["trained_models"] == 3

    assert summary["production_approval"] is False


def test_insufficient_validation_data(
    split,
):

    registry = SensorRegistry()

    engine = MLForecaster(
        registry=registry,

        config=make_config(
            minimum_validation_examples=1000
        ),
    )

    manager = MLTrainingManager(
        forecaster=engine,

        baseline=BaselineForecaster(
            registry=registry
        ),
    )

    result = manager.train(split)

    assert result.trained_models == 0

    assert result.selected_models == 0


def test_test_partition_not_used(
    forecaster,
    split,
):

    manager = MLTrainingManager(
        forecaster=forecaster,

        baseline=BaselineForecaster(
            registry=forecaster.registry
        ),
    )

    original = manager.train(split)

    modified_test = replace(
        split.test,

        examples=tuple(
            replace(
                example,
                target_value=999.0,
            )
            for example
            in split.test.examples
        ),
    )

    modified_split = replace(
        split,
        test=modified_test,
    )

    modified = manager.train(
        modified_split
    )

    assert (
        original.summary()
        == modified.summary()
    )
