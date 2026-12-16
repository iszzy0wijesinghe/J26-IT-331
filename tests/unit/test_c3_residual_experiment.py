"""Configurable residual research experiment tests."""

import json
from pathlib import Path

import pytest
from test_c3_research_training import (
    make_research_dataset,
)

from components.c3_forecasting.hollin_hill_experiment import (
    evaluate_research_dataset,
    run_hollin_hill_experiment,
)
from components.c3_forecasting.ml_config import (
    MLConfig,
    load_ml_config,
)
from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)

CONFIG_PATH = Path("components/c3_forecasting/ml_residual_config.json")


@pytest.fixture(scope="module")
def config():

    data = load_ml_config(CONFIG_PATH).model_dump()

    data.update(
        {
            "minimum_training_examples": 30,
            "minimum_training_origins": 30,
            "random_forest_estimators": 10,
            "gradient_boosting_iterations": 10,
        }
    )

    return MLConfig.model_validate(data)


@pytest.fixture(scope="module")
def experiment(config):

    dataset = make_research_dataset(number_of_origins=240)

    return evaluate_research_dataset(
        dataset,
        SensorRegistry(),
        ml_config=config,
    )


def test_custom_config_contains_six_models(
    config,
):

    assert len(config.enabled_models) == 6


def test_default_config_remains_unchanged():

    config = load_ml_config()

    assert len(config.enabled_models) == 3

    assert config.ml_version == "1.0.0"


def test_custom_config_used(
    experiment,
):

    assert experiment["ml_configuration"]["ml_version"] == "1.1.0"


def test_all_six_candidates_trained(
    experiment,
):

    assert experiment["training_summary"]["trained_models"] == 6


def test_candidate_names_preserved(
    experiment,
    config,
):

    candidates = experiment["training_summary"]["groups"][0]["candidates"]

    names = {item["model"] for item in candidates}

    assert names == set(config.enabled_models)


def test_configuration_fingerprint(
    experiment,
    config,
):

    assert experiment["ml_configuration_sha256"] == configuration_digest(config)


def test_different_configs_have_different_hashes(
    config,
):

    assert configuration_digest(config) != configuration_digest(load_ml_config())


def test_custom_model_selection(
    experiment,
):

    assert experiment["training_summary"]["selected_models"] == 1


def test_independent_evaluation_connected(
    experiment,
):

    assert experiment["independent_evaluation"]["evaluated_models"] == 1


def test_result_json_serializable(
    experiment,
):

    json.dumps(
        experiment,
        allow_nan=False,
    )


def test_missing_config_rejected(
    tmp_path,
):

    with pytest.raises(FileNotFoundError):
        run_hollin_hill_experiment(
            source=tmp_path / "unused.csv",
            ml_config_path=(tmp_path / "missing_config.json"),
            output_root=tmp_path,
        )


def test_custom_config_respects_example_budget(
    tmp_path,
):

    with pytest.raises(
        ValueError,
        match="maximum example budget",
    ):
        run_hollin_hill_experiment(
            source=tmp_path / "unused.csv",
            ml_config_path=CONFIG_PATH,
            maximum_examples=100,
            output_root=tmp_path,
        )


def test_production_approval_disabled(
    experiment,
):

    assert experiment["production_approval"] is False

    assert experiment["independent_evaluation"]["production_approval"] is False
