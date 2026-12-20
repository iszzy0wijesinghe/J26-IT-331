"""Tests for GeoNex operational candidate training."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from components.c3_forecasting import (
    operational_ml_training as training,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    EnvironmentalPartition,
)
from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
)
from components.c3_forecasting.operational_ml_adapter import (
    OperationalMLGroup,
    OperationalMLInputs,
)
from components.c3_forecasting.operational_model_compatibility import (
    ModelFeatureReference,
)

ORIGIN = datetime(
    2026,
    1,
    1,
    tzinfo=UTC,
)


@pytest.fixture
def config():
    return EnvironmentalMLConfig(
        candidate_models=("ridge",),
        ridge_alpha=0.01,
        minimum_training_examples=100,
        minimum_validation_examples=20,
        minimum_validation_coverage=0.9,
        minimum_common_coverage=0.9,
        minimum_improvement_percent=1.0,
    )


def make_partition(
    *,
    group: EnvironmentalGroup,
    partition: str,
    start: int,
    count: int,
) -> EnvironmentalPartition:
    indices = np.arange(
        start,
        start + count,
    )

    values = 0.20 + (indices % 10) * 0.05

    origins = tuple(ORIGIN + timedelta(hours=int(index)) for index in indices)

    targets = tuple(origin + timedelta(minutes=30) for origin in origins)

    return EnvironmentalPartition(
        group=group,
        partition=partition,
        feature_names=("sensor::SM-01::latest_value",),
        X=values.reshape(-1, 1),
        y=values.copy(),
        persistence_predictions=values - 0.10,
        row_ids=tuple(f"example-{index}" for index in indices),
        forecast_origins=origins,
        target_timestamps=targets,
        actual_available_timestamps=targets,
        actual_observation_ids=tuple(f"actual-{index}" for index in indices),
    )


@pytest.fixture
def group():
    identity = EnvironmentalGroup(
        sensor_instance_id="SM-01",
        zone_id="ZONE-A",
        family="soil_moisture",
        canonical_unit="fraction",
        horizon_seconds=1800,
    )

    reference = ModelFeatureReference(
        scope="SENSOR",
        sensor_instance_id="SM-01",
        feature_name="latest_value",
        feature_schema_sha256="a" * 64,
        allow_missing=True,
    )

    return OperationalMLGroup(
        source_origin="SYNTHETIC",
        group=identity,
        calibration_version="1.0.0",
        dataset_sha256="b" * 64,
        split_sha256="c" * 64,
        configuration_hashes={
            "registry_sha256": "1" * 64,
            "readiness_policy_sha256": "2" * 64,
            "feature_config_sha256": "3" * 64,
            "cross_sensor_config_sha256": "4" * 64,
        },
        feature_references=(reference,),
        training=make_partition(
            group=identity,
            partition="TRAINING",
            start=0,
            count=100,
        ),
        validation=make_partition(
            group=identity,
            partition="VALIDATION",
            start=110,
            count=20,
        ),
        planned_training_examples=100,
        planned_validation_examples=20,
        planned_test_examples=30,
    )


@pytest.fixture
def inputs(group):
    return OperationalMLInputs(
        source_origin="SYNTHETIC",
        dataset_sha256=group.dataset_sha256,
        split_sha256=group.split_sha256,
        groups=(group,),
        rejected_groups=(),
    )


def test_error_metrics():
    result = training.calculate_error_metrics(
        np.array([1.0, 2.0, 3.0]),
        np.array([2.0, 1.0, 3.0]),
    )

    assert result["mae"] == pytest.approx(2 / 3)

    assert result["rmse"] == pytest.approx(np.sqrt(2 / 3))

    assert result["bias"] == pytest.approx(0.0)


def test_perfect_predictions():
    result = training.calculate_error_metrics(
        np.array([1.0, 2.0]),
        np.array([1.0, 2.0]),
    )

    assert result["mae"] == 0.0

    assert result["rmse"] == 0.0


def test_empty_metrics_rejected():
    with pytest.raises(ValueError):
        training.calculate_error_metrics(
            np.array([]),
            np.array([]),
        )


def test_mismatched_dimensions():
    with pytest.raises(ValueError):
        training.calculate_error_metrics(
            np.array([1.0, 2.0]),
            np.array([1.0]),
        )


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_invalid_prediction(value):
    with pytest.raises(ValueError):
        training.calculate_error_metrics(
            np.array([1.0]),
            np.array([value]),
        )


def test_baseline_improvement():
    result = training.calculate_improvement_percent(
        candidate_mae=0.1,
        baseline_mae=0.2,
    )

    assert result == pytest.approx(50.0)


def test_worse_than_baseline():
    result = training.calculate_improvement_percent(
        candidate_mae=0.3,
        baseline_mae=0.2,
    )

    assert result == pytest.approx(-50.0)


def test_perfect_baseline():
    result = training.calculate_improvement_percent(
        candidate_mae=0.0,
        baseline_mae=0.0,
    )

    assert result is None


def test_invalid_mae():
    with pytest.raises(ValueError):
        training.calculate_improvement_percent(
            candidate_mae=-1.0,
            baseline_mae=0.1,
        )


def test_group_readiness(group, config):
    result = training.validate_group(
        group,
        config,
    )

    assert result == ()


def test_insufficient_training_examples(
    group,
    config,
):
    smaller = replace(
        group,
        training=make_partition(
            group=group.group,
            partition="TRAINING",
            start=0,
            count=10,
        ),
    )

    result = training.validate_group(
        smaller,
        config,
    )

    assert "INSUFFICIENT_TRAINING_EXAMPLES" in result


def test_insufficient_validation_examples(
    group,
    config,
):
    smaller = replace(
        group,
        validation=make_partition(
            group=group.group,
            partition="VALIDATION",
            start=110,
            count=5,
        ),
    )

    result = training.validate_group(
        smaller,
        config,
    )

    assert "INSUFFICIENT_VALIDATION_EXAMPLES" in result


def test_planned_validation_coverage(
    group,
    config,
):
    modified = replace(
        group,
        planned_validation_examples=100,
    )

    result = training.validate_group(
        modified,
        config,
    )

    assert "INSUFFICIENT_VALIDATION_COVERAGE" in result


def test_perfect_candidate_selected(
    group,
    config,
):
    result = training.evaluate_validation_predictions(
        group=group,
        predictions=group.validation.y.copy(),
        config=config,
    )

    assert result["eligible_for_selection"] is True

    assert result["improvement_percent"] == (pytest.approx(100.0))


def test_poor_candidate_rejected(
    group,
    config,
):
    result = training.evaluate_validation_predictions(
        group=group,
        predictions=(group.validation.y + 1.0),
        config=config,
    )

    assert result["eligible_for_selection"] is False

    assert "INSUFFICIENT_BASELINE_IMPROVEMENT" in result["rejection_reasons"]


def test_perfect_persistence_rejected(
    group,
    config,
):
    validation = replace(
        group.validation,
        persistence_predictions=(group.validation.y.copy()),
    )

    modified = replace(
        group,
        validation=validation,
    )

    result = training.evaluate_validation_predictions(
        group=modified,
        predictions=validation.y.copy(),
        config=config,
    )

    assert result["eligible_for_selection"] is False

    assert "PERFECT_BASELINE_CANNOT_BE_IMPROVED" in result["rejection_reasons"]


def test_validation_coverage_rejection(
    group,
    config,
):
    modified = replace(
        group,
        planned_validation_examples=100,
    )

    result = training.evaluate_validation_predictions(
        group=modified,
        predictions=modified.validation.y.copy(),
        config=config,
    )

    assert result["validation_coverage"] == 0.2

    assert result["eligible_for_selection"] is False


def test_real_ridge_training(
    group,
    config,
):
    report, pipeline = training.train_group_candidates(
        group=group,
        config=config,
    )

    assert pipeline is not None

    assert report["selected_candidate"] == "ridge"

    assert report["fitted_candidate_count"] == 1

    assert report["eligible_candidate_count"] == 1

    assert report["status"] == ("SELECTED_FOR_INDEPENDENT_EVALUATION")


def test_candidate_failure(
    group,
    config,
    monkeypatch,
):
    def fail(*args, **kwargs):
        raise ValueError("Controlled model failure")

    monkeypatch.setattr(
        training,
        "fit_candidate",
        fail,
    )

    report, pipeline = training.train_group_candidates(
        group=group,
        config=config,
    )

    assert pipeline is None

    assert report["selected_candidate"] is None

    assert report["candidates"][0]["status"] == ("CANDIDATE_EXECUTION_FAILED")


def test_rank_is_deterministic():
    first = {
        "model_name": "ridge",
        "validation": {
            "candidate_metrics": {
                "mae": 0.1,
                "rmse": 0.2,
            },
        },
    }

    second = {
        "model_name": "random_forest",
        "validation": {
            "candidate_metrics": {
                "mae": 0.2,
                "rmse": 0.3,
            },
        },
    }

    assert training.candidate_rank(first) < training.candidate_rank(second)


def test_training_acknowledgement_required(
    inputs,
    config,
    tmp_path,
):
    with pytest.raises(
        ValueError,
        match="acknowledgement",
    ):
        training.run_operational_training(
            inputs=inputs,
            config=config,
            output_root=tmp_path,
        )

    assert not list(tmp_path.iterdir())


def test_empty_operational_inputs(
    inputs,
    config,
    tmp_path,
):
    empty = replace(
        inputs,
        groups=(),
    )

    report = training.run_operational_training(
        inputs=empty,
        config=config,
        output_root=tmp_path,
        acknowledge_development_training=True,
    )

    assert report["status"] == ("NO_ELIGIBLE_TRAINING_GROUPS")

    assert report["models_trained"] is False

    assert report["selected_candidate_count"] == 0


def test_selected_candidate_artifact(
    inputs,
    config,
    tmp_path,
):
    report = training.run_operational_training(
        inputs=inputs,
        config=config,
        output_root=tmp_path,
        acknowledge_development_training=True,
    )

    assert report["selected_candidate_count"] == 1

    artifact = report["artifacts"][0]

    directory = tmp_path / report["run_id"] / artifact["model_id"]

    model = directory / "model.joblib"

    metadata_path = directory / "candidate_metadata.json"

    assert model.is_file()

    assert metadata_path.is_file()

    assert training.file_sha256(model) == (artifact["model_artifact_sha256"])

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    checksum = metadata.pop("candidate_metadata_sha256")

    assert training.canonical_sha256(metadata) == checksum

    assert metadata["source_origin"] == "SYNTHETIC"

    assert metadata["horizon_seconds"] == 1800

    assert metadata["production_approval"] is False


def test_training_report_integrity(
    inputs,
    config,
    tmp_path,
):
    report = training.run_operational_training(
        inputs=inputs,
        config=config,
        output_root=tmp_path,
        acknowledge_development_training=True,
    )

    path = tmp_path / report["run_id"] / "training_report.json"

    saved = json.loads(path.read_text(encoding="utf-8"))

    assert saved == report

    checksum = saved.pop("training_report_sha256")

    assert training.canonical_sha256(saved) == checksum


def test_independent_test_not_accessed(
    inputs,
    config,
    tmp_path,
):
    report = training.run_operational_training(
        inputs=inputs,
        config=config,
        output_root=tmp_path,
        acknowledge_development_training=True,
    )

    assert report["independent_test_loaded"] is False

    assert report["independent_test_completed"] is False


def test_no_automatic_deployment(
    inputs,
    config,
    tmp_path,
):
    report = training.run_operational_training(
        inputs=inputs,
        config=config,
        output_root=tmp_path,
        acknowledge_development_training=True,
    )

    assert report["operational_models_registered"] is False

    assert report["forecasting_authorized"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False


def test_input_identity_mismatch(
    inputs,
    config,
    tmp_path,
):
    modified = replace(
        inputs,
        source_origin="PHYSICAL_DEMO",
    )

    with pytest.raises(
        ValueError,
        match="identity mismatch",
    ):
        training.run_operational_training(
            inputs=modified,
            config=config,
            output_root=tmp_path,
            acknowledge_development_training=True,
        )


def test_existing_artifact_not_overwritten(
    tmp_path,
):
    path = tmp_path / "report.json"

    training.write_json(
        path,
        {"version": 1},
    )

    with pytest.raises(FileExistsError):
        training.write_json(
            path,
            {"version": 2},
        )

    assert json.loads(path.read_text(encoding="utf-8")) == {"version": 1}


def test_checksum_determinism():
    first = {
        "a": 1,
        "b": 2,
    }

    second = {
        "b": 2,
        "a": 1,
    }

    assert training.canonical_sha256(first) == training.canonical_sha256(second)
