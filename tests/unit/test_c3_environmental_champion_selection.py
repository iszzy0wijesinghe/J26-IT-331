"""Tests for validation-only environmental model selection."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from components.c3_forecasting.environmental_baseline_evaluator import (
    EnvironmentalBaselineConfig,
)
from components.c3_forecasting.environmental_champion_selection import (
    load_group_predictions,
    parse_optional_prediction,
    select_environmental_group,
    verify_selected_artifact,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    EnvironmentalPartition,
)
from components.c3_forecasting.environmental_dataset_splitter import (
    file_sha256,
)
from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
)
from components.c3_forecasting.environmental_ml_training import (
    evaluate_candidate,
)

START = datetime(
    2021,
    1,
    1,
    tzinfo=UTC,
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


@pytest.fixture
def ml_config():
    return EnvironmentalMLConfig(
        minimum_training_examples=2,
        minimum_validation_examples=2,
        minimum_validation_coverage=0.80,
        minimum_common_coverage=0.80,
        minimum_improvement_percent=1.0,
    )


@pytest.fixture
def baseline_config():
    return EnvironmentalBaselineConfig(
        minimum_examples=2,
        minimum_unique_actual_targets=2,
        minimum_unique_forecast_origins=2,
        minimum_coverage=0.80,
    )


def make_partition(
    group,
    *,
    partition,
    actual,
    persistence,
    start_hour,
):
    count = len(actual)

    origins = tuple(START + timedelta(hours=start_hour + index) for index in range(count))

    targets = tuple(origin + timedelta(hours=1) for origin in origins)

    return EnvironmentalPartition(
        group=group,
        partition=partition,
        feature_names=("feature_a",),
        X=np.zeros(
            (count, 1),
            dtype=float,
        ),
        y=np.asarray(
            actual,
            dtype=float,
        ),
        persistence_predictions=np.asarray(
            persistence,
            dtype=float,
        ),
        row_ids=tuple(f"row-{start_hour + index}" for index in range(count)),
        forecast_origins=origins,
        target_timestamps=targets,
        actual_available_timestamps=targets,
        actual_observation_ids=tuple(f"actual-{start_hour + index}" for index in range(count)),
    )


@pytest.fixture
def training(group):
    return make_partition(
        group,
        partition="TRAINING",
        actual=[0.10] * 5,
        persistence=[0.09] * 5,
        start_hour=0,
    )


@pytest.fixture
def validation(group):
    return make_partition(
        group,
        partition="VALIDATION",
        actual=[
            0.30,
            0.31,
            0.32,
            0.33,
            0.34,
        ],
        persistence=[
            0.35,
            0.36,
            0.37,
            0.38,
            0.39,
        ],
        start_hour=20,
    )


def make_candidate_records(
    training,
    validation,
    predictions,
    config,
):
    records = {}

    median = float(np.median(training.y))

    for name, values in predictions.items():
        evaluation = evaluate_candidate(
            validation,
            predictions=values,
            training_median=median,
            config=config,
        )

        records[name] = {
            "model_name": name,
            "status": "FITTED",
            "artifact_path": (f"models/{name}.joblib"),
            "artifact_sha256": "a" * 64,
            **evaluation,
        }

    return records


def run_selection(
    training,
    validation,
    predictions,
    ml_config,
    baseline_config,
):
    records = make_candidate_records(
        training,
        validation,
        predictions,
        ml_config,
    )

    return select_environmental_group(
        training,
        validation,
        candidate_predictions=predictions,
        candidate_records=records,
        ml_config=ml_config,
        baseline_config=baseline_config,
    )


def test_ml_candidate_selected(
    training,
    validation,
    ml_config,
    baseline_config,
):
    predictions = {
        "residual_ridge": validation.y.copy(),
    }

    result = run_selection(
        training,
        validation,
        predictions,
        ml_config,
        baseline_config,
    )

    assert result["selected_strategy"] == "ML"

    assert result["selected_model"] == ("residual_ridge")

    assert result["matched_improvement_percent"] == pytest.approx(100.0)


def test_best_ml_candidate_selected(
    training,
    validation,
    ml_config,
    baseline_config,
):
    predictions = {
        "residual_ridge": (validation.y + 0.01),
        "residual_random_forest": (validation.y + 0.001),
    }

    result = run_selection(
        training,
        validation,
        predictions,
        ml_config,
        baseline_config,
    )

    assert result["selected_model"] == ("residual_random_forest")


def test_deterministic_tie_breaking(
    training,
    validation,
    ml_config,
    baseline_config,
):
    predictions = {
        "residual_ridge": validation.y.copy(),
        "residual_random_forest": validation.y.copy(),
    }

    result = run_selection(
        training,
        validation,
        predictions,
        ml_config,
        baseline_config,
    )

    assert result["selected_model"] == ("residual_random_forest")


def test_persistence_fallback(
    training,
    validation,
    ml_config,
    baseline_config,
):
    predictions = {
        "ridge": np.full(
            validation.sample_count,
            0.90,
        )
    }

    result = run_selection(
        training,
        validation,
        predictions,
        ml_config,
        baseline_config,
    )

    assert result["selected_strategy"] == "BASELINE"

    assert result["selected_model"] == "persistence"


def test_training_median_fallback(
    training,
    group,
    ml_config,
    baseline_config,
):
    validation = make_partition(
        group,
        partition="VALIDATION",
        actual=[0.10] * 5,
        persistence=[0.20] * 5,
        start_hour=20,
    )

    result = run_selection(
        training,
        validation,
        {},
        ml_config,
        baseline_config,
    )

    assert result["selected_model"] == ("training_median")

    assert result["selected_validation_metrics"]["mae"] == 0.0


def test_insufficient_baseline_coverage_abstains(
    training,
    group,
    ml_config,
    baseline_config,
):
    validation = make_partition(
        group,
        partition="VALIDATION",
        actual=[0.30] * 5,
        persistence=[
            0.35,
            0.35,
            0.35,
            np.nan,
            np.nan,
        ],
        start_hour=20,
    )

    result = run_selection(
        training,
        validation,
        {},
        ml_config,
        baseline_config,
    )

    assert result["selection_status"] == "ABSTAIN"

    assert result["selected_model"] is None

    assert result["selection_reason"] == ("INSUFFICIENT_MATCHED_BASELINE_EVIDENCE")


def test_common_candidate_targets_used(
    training,
    validation,
    ml_config,
    baseline_config,
):
    first = validation.y.copy()
    second = validation.y.copy()

    first[0] = np.nan
    second[0] = np.nan

    result = run_selection(
        training,
        validation,
        {
            "residual_ridge": first,
            "residual_random_forest": second,
        },
        ml_config,
        baseline_config,
    )

    for comparison in result["candidate_comparisons"]:
        assert comparison["shared_target_metrics"]["scored_examples"] == 4


def test_insufficient_shared_targets_falls_back(
    training,
    validation,
    ml_config,
    baseline_config,
):
    first = validation.y.copy()
    second = validation.y.copy()

    first[0] = np.nan
    second[1] = np.nan

    result = run_selection(
        training,
        validation,
        {
            "residual_ridge": first,
            "residual_random_forest": second,
        },
        ml_config,
        baseline_config,
    )

    assert result["selected_strategy"] == "BASELINE"

    assert result["verified_eligible_candidates"] == 2


def test_tampered_eligibility_rejected(
    training,
    validation,
    ml_config,
    baseline_config,
):
    predictions = {
        "ridge": np.full(
            validation.sample_count,
            0.90,
        )
    }

    records = make_candidate_records(
        training,
        validation,
        predictions,
        ml_config,
    )

    records["ridge"]["eligible_for_independent_evaluation"] = True

    with pytest.raises(
        ValueError,
        match="eligibility did not reproduce",
    ):
        select_environmental_group(
            training,
            validation,
            candidate_predictions=predictions,
            candidate_records=records,
            ml_config=ml_config,
            baseline_config=baseline_config,
        )


def test_selection_not_production_approval(
    training,
    validation,
    ml_config,
    baseline_config,
):
    result = run_selection(
        training,
        validation,
        {"residual_ridge": validation.y.copy()},
        ml_config,
        baseline_config,
    )

    assert result["test_evaluated"] is False

    assert result["forecast_reliability_established"] is False

    assert result["production_approval"] is False


def test_missing_prediction_value():
    assert np.isnan(parse_optional_prediction(None))


def test_zero_prediction_value():
    assert parse_optional_prediction(0) == 0.0


@pytest.mark.parametrize(
    "value",
    [
        True,
        "0.5",
        float("nan"),
        float("inf"),
    ],
)
def test_invalid_saved_prediction(value):
    with pytest.raises(ValueError):
        parse_optional_prediction(value)


def make_prediction_records(validation):
    records = []

    for index in range(validation.sample_count):
        records.append(
            {
                **validation.group.summary(),
                "partition": "VALIDATION",
                "model_name": "ridge",
                "row_id": validation.row_ids[index],
                "forecast_origin": (validation.forecast_origins[index].isoformat()),
                "target_at": (validation.target_timestamps[index].isoformat()),
                "actual_available_at": (validation.actual_available_timestamps[index].isoformat()),
                "actual_observation_id": (validation.actual_observation_ids[index]),
                "actual_value": float(validation.y[index]),
                "persistence_prediction": float(validation.persistence_predictions[index]),
                "predicted_value": float(validation.y[index]),
                "production_approval": False,
            }
        )

    return records


def test_saved_predictions_loaded(validation):
    predictions = load_group_predictions(
        make_prediction_records(validation),
        validation=validation,
        fitted_models={"ridge"},
    )

    assert np.allclose(
        predictions["ridge"],
        validation.y,
    )


def test_duplicate_prediction_rejected(validation):
    records = make_prediction_records(validation)

    records.append(records[0])

    with pytest.raises(
        ValueError,
        match="Duplicate saved validation prediction",
    ):
        load_group_predictions(
            records,
            validation=validation,
            fitted_models={"ridge"},
        )


def test_missing_prediction_rejected(validation):
    records = make_prediction_records(validation)

    with pytest.raises(
        ValueError,
        match="Incomplete validation prediction matrix",
    ):
        load_group_predictions(
            records[:-1],
            validation=validation,
            fitted_models={"ridge"},
        )


def test_tampered_actual_value_rejected(validation):
    records = make_prediction_records(validation)

    records[0]["actual_value"] = 0.99

    with pytest.raises(
        ValueError,
        match="Saved actual target mismatch",
    ):
        load_group_predictions(
            records,
            validation=validation,
            fitted_models={"ridge"},
        )


def test_tampered_actual_identity_rejected(validation):
    records = make_prediction_records(validation)

    records[0]["actual_observation_id"] = "wrong"

    with pytest.raises(ValueError):
        load_group_predictions(
            records,
            validation=validation,
            fitted_models={"ridge"},
        )


def test_tampered_persistence_rejected(validation):
    records = make_prediction_records(validation)

    records[0]["persistence_prediction"] = 0.99

    with pytest.raises(
        ValueError,
        match="Saved persistence prediction mismatch",
    ):
        load_group_predictions(
            records,
            validation=validation,
            fitted_models={"ridge"},
        )


def test_test_prediction_rejected(validation):
    records = make_prediction_records(validation)

    records[0]["partition"] = "TEST"

    with pytest.raises(ValueError):
        load_group_predictions(
            records,
            validation=validation,
            fitted_models={"ridge"},
        )


def test_selected_artifact_checksum(tmp_path):
    path = tmp_path / "model.joblib"

    path.write_bytes(b"test artifact")

    selection = {
        "selected_strategy": "ML",
        "selected_artifact_path": path.name,
        "selected_artifact_sha256": file_sha256(path),
    }

    verify_selected_artifact(
        selection,
        experiment_directory=tmp_path,
    )


def test_modified_artifact_rejected(tmp_path):
    path = tmp_path / "model.joblib"

    path.write_bytes(b"original artifact")

    selection = {
        "selected_strategy": "ML",
        "selected_artifact_path": path.name,
        "selected_artifact_sha256": file_sha256(path),
    }

    path.write_bytes(b"modified artifact")

    with pytest.raises(
        ValueError,
        match="Checksum mismatch",
    ):
        verify_selected_artifact(
            selection,
            experiment_directory=tmp_path,
        )


def test_artifact_path_escape_rejected(tmp_path):
    selection = {
        "selected_strategy": "ML",
        "selected_artifact_path": "../model.joblib",
        "selected_artifact_sha256": "a" * 64,
    }

    with pytest.raises(ValueError):
        verify_selected_artifact(
            selection,
            experiment_directory=tmp_path,
        )
