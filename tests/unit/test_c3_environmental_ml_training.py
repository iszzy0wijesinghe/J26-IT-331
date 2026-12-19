"""Tests for multivariate environmental ML model training."""

import gzip
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import joblib
import numpy as np
import pytest

from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    EnvironmentalPartition,
)
from components.c3_forecasting.environmental_ml_config import (
    SUPPORTED_MODELS,
    EnvironmentalMLConfig,
    load_environmental_ml_config,
)
from components.c3_forecasting.environmental_ml_training import (
    build_model_pipeline,
    evaluate_candidate,
    fit_candidate,
    is_residual_model,
    predict_candidate,
    run_environmental_ml_experiment,
    training_mask_for_model,
    verify_baseline_report,
    verify_training_pair,
)

START = datetime(
    2021,
    1,
    1,
    tzinfo=UTC,
)


@pytest.fixture
def config():
    return EnvironmentalMLConfig(
        maximum_selected_features=3,
        minimum_training_examples=2,
        minimum_validation_examples=2,
        minimum_validation_coverage=0.80,
        minimum_common_coverage=0.80,
        random_forest_estimators=3,
        random_forest_max_depth=3,
        random_forest_min_samples_leaf=1,
        random_forest_jobs=1,
        gradient_boosting_iterations=3,
        gradient_boosting_max_leaf_nodes=3,
        gradient_boosting_min_samples_leaf=2,
    )


@pytest.fixture
def group():
    return EnvironmentalGroup(
        sensor_instance_id="HH-SM-01",
        zone_id="HH-LOCATION-01",
        family="soil_moisture",
        canonical_unit="fraction",
        horizon_seconds=3600,
    )


def make_partition(
    group,
    *,
    partition,
    count,
    start_hour,
):
    indices = np.arange(
        count,
        dtype=float,
    )

    actual = 0.30 + indices / 100.0

    persistence = actual - 0.01

    if count > 2:
        persistence[2] = np.nan

    X = np.column_stack(
        [
            indices / 100.0,
            np.sin(indices),
            persistence,
        ]
    )

    origins = tuple(START + timedelta(hours=start_hour + index) for index in range(count))

    target_times = tuple(origin + timedelta(hours=1) for origin in origins)

    return EnvironmentalPartition(
        group=group,
        partition=partition,
        feature_names=(
            "feature_a",
            "feature_b",
            "feature_c",
        ),
        X=X,
        y=actual,
        persistence_predictions=persistence,
        row_ids=tuple(f"row-{start_hour + index}" for index in range(count)),
        forecast_origins=origins,
        target_timestamps=target_times,
        actual_available_timestamps=target_times,
        actual_observation_ids=tuple(f"actual-{start_hour + index}" for index in range(count)),
    )


@pytest.fixture
def training(group):
    return make_partition(
        group,
        partition="TRAINING",
        count=24,
        start_hour=0,
    )


@pytest.fixture
def validation(group):
    return make_partition(
        group,
        partition="VALIDATION",
        count=5,
        start_hour=40,
    )


def test_default_configuration():
    config = load_environmental_ml_config()

    assert config.random_state == 42

    assert len(config.candidate_models) == 6

    assert config.maximum_selected_features == 128


def test_unknown_model_configuration():
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(candidate_models=("unknown",))


def test_duplicate_model_configuration():
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(
            candidate_models=(
                "ridge",
                "ridge",
            )
        )


def test_empty_model_configuration():
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(candidate_models=())


@pytest.mark.parametrize(
    "coverage",
    [
        -0.1,
        0.0,
        1.1,
        True,
        float("nan"),
    ],
)
def test_invalid_validation_coverage(coverage):
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(minimum_validation_coverage=coverage)


def test_invalid_selected_features():
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(maximum_selected_features=0)


def test_invalid_random_state():
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(random_state=-1)


def test_invalid_minimum_training_examples():
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(minimum_training_examples=1)


def test_invalid_ridge_alpha():
    with pytest.raises(ValueError):
        EnvironmentalMLConfig(ridge_alpha=0)


def test_direct_model_identity():
    assert is_residual_model("ridge") is False


def test_residual_model_identity():
    assert is_residual_model("residual_ridge") is True


def test_unknown_model_rejected():
    with pytest.raises(ValueError):
        is_residual_model("unknown")


@pytest.mark.parametrize(
    "model_name",
    SUPPORTED_MODELS,
)
def test_create_model_pipeline(
    config,
    model_name,
):
    pipeline = build_model_pipeline(
        model_name=model_name,
        feature_count=3,
        config=config,
    )

    assert "imputer" in pipeline.named_steps
    assert "feature_selector" in pipeline.named_steps
    assert "regressor" in pipeline.named_steps


def test_ridge_scaler(config):
    pipeline = build_model_pipeline(
        model_name="ridge",
        feature_count=3,
        config=config,
    )

    assert "scaler" in pipeline.named_steps


def test_gradient_boosting_early_stopping_disabled(config):
    pipeline = build_model_pipeline(
        model_name="hist_gradient_boosting",
        feature_count=3,
        config=config,
    )

    assert pipeline.named_steps["regressor"].early_stopping is False


def test_direct_training_mask(training):
    mask = training_mask_for_model(
        training,
        model_name="ridge",
    )

    assert mask.sum() == 24


def test_residual_training_mask(training):
    mask = training_mask_for_model(
        training,
        model_name="residual_ridge",
    )

    assert mask.sum() == 23
    assert mask[2] == np.bool_(False)


def test_fit_validation_data_rejected(
    validation,
    config,
):
    with pytest.raises(ValueError):
        fit_candidate(
            validation,
            model_name="ridge",
            config=config,
        )


def test_insufficient_training_evidence(
    training,
    config,
):
    config = replace(
        config,
        minimum_training_examples=100,
    )

    with pytest.raises(ValueError):
        fit_candidate(
            training,
            model_name="ridge",
            config=config,
        )


@pytest.mark.parametrize(
    "model_name",
    SUPPORTED_MODELS,
)
def test_all_candidate_models_fit_and_predict(
    model_name,
    training,
    validation,
    config,
):
    pipeline, count = fit_candidate(
        training,
        model_name=model_name,
        config=config,
    )

    predictions = predict_candidate(
        pipeline,
        validation,
        model_name=model_name,
    )

    assert predictions.shape == (5,)

    if is_residual_model(model_name):
        assert count == 23

        assert np.isnan(predictions[2])

        assert np.isfinite(predictions).sum() == 4

    else:
        assert count == 24

        assert np.isfinite(predictions).all()


def test_residual_prediction_reconstruction(
    validation,
):
    class ConstantResidual:
        def predict(self, X):
            return np.full(
                len(X),
                0.02,
            )

    predictions = predict_candidate(
        ConstantResidual(),
        validation,
        model_name="residual_ridge",
    )

    mask = np.isfinite(validation.persistence_predictions)

    assert np.allclose(
        predictions[mask],
        validation.persistence_predictions[mask] + 0.02,
    )

    assert np.isnan(predictions[~mask]).all()


def test_strongest_baseline_comparison(
    validation,
    config,
):
    result = evaluate_candidate(
        validation,
        predictions=validation.y.copy(),
        training_median=0.10,
        config=config,
    )

    assert result["matched_comparison"]["strongest_baseline"] == "persistence"

    assert result["matched_comparison"]["improvement_percent"] == pytest.approx(100.0)


def test_perfect_candidate_is_research_eligible(
    validation,
    config,
):
    result = evaluate_candidate(
        validation,
        predictions=validation.y.copy(),
        training_median=0.10,
        config=config,
    )

    assert result["eligible_for_independent_evaluation"] is True

    assert result["production_approval"] is False


def test_poor_candidate_rejected(
    validation,
    config,
):
    result = evaluate_candidate(
        validation,
        predictions=np.full(
            5,
            0.90,
        ),
        training_median=0.10,
        config=config,
    )

    assert result["eligible_for_independent_evaluation"] is False

    assert "INSUFFICIENT_IMPROVEMENT_OVER_STRONGEST_BASELINE" in result["rejection_reasons"]


def test_insufficient_candidate_coverage(
    validation,
    config,
):
    predictions = np.full(
        5,
        np.nan,
    )

    predictions[0] = validation.y[0]

    result = evaluate_candidate(
        validation,
        predictions=predictions,
        training_median=0.10,
        config=config,
    )

    assert "INSUFFICIENT_CANDIDATE_COVERAGE" in result["rejection_reasons"]


def test_insufficient_matched_coverage(
    validation,
    config,
):
    config = replace(
        config,
        minimum_common_coverage=0.90,
    )

    result = evaluate_candidate(
        validation,
        predictions=validation.y.copy(),
        training_median=0.10,
        config=config,
    )

    assert "INSUFFICIENT_MATCHED_COVERAGE" in result["rejection_reasons"]


def test_training_partition_cannot_select_model(
    training,
    config,
):
    with pytest.raises(ValueError):
        evaluate_candidate(
            training,
            predictions=training.y.copy(),
            training_median=0.10,
            config=config,
        )


def test_valid_training_pair(
    training,
    validation,
):
    verify_training_pair(
        training,
        validation,
    )


def test_overlapping_training_pair(
    training,
    group,
):
    validation = make_partition(
        group,
        partition="VALIDATION",
        count=5,
        start_hour=0,
    )

    with pytest.raises(ValueError):
        verify_training_pair(
            training,
            validation,
        )


def test_training_availability_leakage(
    training,
    group,
):
    validation = make_partition(
        group,
        partition="VALIDATION",
        count=5,
        start_hour=24,
    )

    with pytest.raises(
        ValueError,
        match="Late training labels leak into validation",
    ):
        verify_training_pair(
            training,
            validation,
        )
@pytest.fixture
def experiment_dataset(
    group,
    training,
    validation,
):
    def get_partition(
        *,
        sensor_instance_id,
        horizon_seconds,
        partition,
    ):
        assert sensor_instance_id == group.sensor_instance_id

        assert horizon_seconds == group.horizon_seconds

        if partition == "TRAINING":
            return training

        if partition == "VALIDATION":
            return validation

        raise AssertionError("Independent test access is forbidden")

    return SimpleNamespace(
        groups=(group,),
        group_count=1,
        feature_count=3,
        parent_dataset_sha256="a" * 64,
        split_manifest_sha256="b" * 64,
        test_access_enabled=False,
        get_partition=get_partition,
    )


@pytest.fixture
def baseline_report_path(tmp_path):

    path = tmp_path / "baseline_report.json"

    report = {
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "test_evaluated": False,
        "parent_dataset_sha256": "a" * 64,
        "split_manifest_sha256": "b" * 64,
        "feature_count": 3,
        "target_group_count": 1,
    }

    path.write_text(
        json.dumps(report),
        encoding="utf-8",
    )

    return path


def test_baseline_dataset_identity(
    experiment_dataset,
    baseline_report_path,
):
    report = json.loads(baseline_report_path.read_text(encoding="utf-8"))

    report["parent_dataset_sha256"] = "c" * 64

    with pytest.raises(ValueError):
        verify_baseline_report(
            report,
            experiment_dataset,
        )


def test_research_acknowledgement_required(
    experiment_dataset,
    baseline_report_path,
    tmp_path,
    config,
):
    with pytest.raises(PermissionError):
        run_environmental_ml_experiment(
            experiment_dataset,
            baseline_report_path=baseline_report_path,
            output_root=tmp_path / "models",
            config=config,
        )


def test_test_access_rejected(
    experiment_dataset,
    baseline_report_path,
    tmp_path,
    config,
):
    experiment_dataset.test_access_enabled = True

    with pytest.raises(ValueError):
        run_environmental_ml_experiment(
            experiment_dataset,
            baseline_report_path=baseline_report_path,
            output_root=tmp_path / "models",
            config=config,
            acknowledge_provisional_research=True,
        )


def test_end_to_end_ml_experiment(
    experiment_dataset,
    baseline_report_path,
    tmp_path,
    config,
):
    config = replace(
        config,
        candidate_models=(
            "ridge",
            "residual_ridge",
        ),
    )

    output = run_environmental_ml_experiment(
        experiment_dataset,
        baseline_report_path=baseline_report_path,
        output_root=tmp_path / "models",
        config=config,
        acknowledge_provisional_research=True,
    )

    report = json.loads((output / "environmental_ml_report.json").read_text(encoding="utf-8"))

    assert report["status"] == "COMPLETED"
    assert report["fitted_candidate_count"] == 2
    assert report["candidate_attempt_count"] == 2
    assert report["validation_prediction_count"] == 10

    assert report["test_evaluated"] is False
    assert report["champion_selected"] is False
    assert report["production_approval"] is False

    candidate = report["groups"][0]["candidates"][0]

    artifact_path = output / candidate["artifact_path"]

    assert artifact_path.exists()

    artifact = joblib.load(artifact_path)

    assert artifact["model_name"] == "ridge"

    assert artifact["production_approval"] is False

    with gzip.open(
        output / "validation_predictions.jsonl.gz",
        "rt",
        encoding="utf-8",
    ) as handle:
        records = [json.loads(line) for line in handle]

    assert len(records) == 10

    assert all(record["partition"] == "VALIDATION" for record in records)


def test_insufficient_training_group_skipped(
    experiment_dataset,
    baseline_report_path,
    tmp_path,
    config,
):
    config = replace(
        config,
        candidate_models=("ridge",),
        minimum_training_examples=100,
    )

    output = run_environmental_ml_experiment(
        experiment_dataset,
        baseline_report_path=baseline_report_path,
        output_root=tmp_path / "models",
        config=config,
        acknowledge_provisional_research=True,
    )

    report = json.loads((output / "environmental_ml_report.json").read_text(encoding="utf-8"))

    assert report["fitted_candidate_count"] == 0
    assert report["skipped_candidate_count"] == 1

    assert report["research_fit_executed"] is False
