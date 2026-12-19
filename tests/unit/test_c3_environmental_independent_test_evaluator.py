"""Tests for frozen environmental forecasting evaluation."""

import json
from datetime import UTC, datetime, timedelta
from io import StringIO

import numpy as np
import pytest

from components.c3_forecasting.environmental_baseline_evaluator import (
    EnvironmentalBaselineConfig,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    EnvironmentalPartition,
)
from components.c3_forecasting.environmental_independent_test_evaluator import (
    count_range_violations,
    evaluate_frozen_strategy,
    load_selected_pipeline,
    run_independent_environmental_test,
    score_test_predictions,
    validate_frozen_selection,
    verify_frozen_training_median,
    verify_test_separation,
    write_test_predictions,
)
from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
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
def test_partition(group):
    return make_partition(
        group,
        partition="TEST",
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
        start_hour=40,
    )


@pytest.fixture
def ml_selection(group):
    return {
        **group.summary(),
        "selection_status": "PROVISIONAL_SELECTED",
        "selected_strategy": "ML",
        "selected_model": "residual_ridge",
        "selected_artifact_path": ("models/residual_ridge.joblib"),
        "selected_artifact_sha256": "a" * 64,
        "training_target_median": 0.10,
        "selection_reason": ("LOWEST_ELIGIBLE_MAE_ON_SHARED_TARGETS"),
        "test_evaluated": False,
        "production_approval": False,
    }


def evaluate(
    test,
    selection,
    predictions,
    ml_config,
    baseline_config,
    *,
    training_median=0.10,
):
    return evaluate_frozen_strategy(
        test,
        selection=selection,
        predictions=np.asarray(
            predictions,
            dtype=float,
        ),
        training_median=training_median,
        ml_config=ml_config,
        baseline_config=baseline_config,
    )


def test_independent_prediction_mae(test_partition):
    metrics = score_test_predictions(
        test_partition,
        test_partition.y + 0.01,
    )

    assert metrics["mae"] == pytest.approx(0.01)


def test_ml_improvement_reproduced(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    report = evaluate(
        test_partition,
        ml_selection,
        test_partition.y.copy(),
        ml_config,
        baseline_config,
    )

    assert report["test_status"] == ("MEETS_RESEARCH_TEST_SCREEN")

    assert report["matched_comparison"]["matched_improvement_percent"] == pytest.approx(100.0)


def test_ml_improvement_not_reproduced(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    report = evaluate(
        test_partition,
        ml_selection,
        test_partition.y + 0.10,
        ml_config,
        baseline_config,
    )

    assert report["test_status"] == ("REVIEW_REQUIRED")

    assert "ML_IMPROVEMENT_NOT_REPRODUCED" in report["review_reasons"]

    assert report["replacement_selected"] is False


def test_insufficient_test_coverage(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    predictions = np.full(
        5,
        np.nan,
    )

    predictions[0] = test_partition.y[0]

    report = evaluate(
        test_partition,
        ml_selection,
        predictions,
        ml_config,
        baseline_config,
    )

    assert report["test_status"] == ("REVIEW_REQUIRED")

    assert "INSUFFICIENT_ML_TEST_COVERAGE" in report["review_reasons"]


def test_persistence_baseline_passes(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    selected = {
        **ml_selection,
        "selected_strategy": "BASELINE",
        "selected_model": "persistence",
    }

    report = evaluate(
        test_partition,
        selected,
        test_partition.persistence_predictions,
        ml_config,
        baseline_config,
    )

    assert report["test_status"] == ("MEETS_RESEARCH_TEST_SCREEN")

    assert report["selected_model"] == "persistence"


def test_baseline_underperformance_recorded(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    selected = {
        **ml_selection,
        "selected_strategy": "BASELINE",
        "selected_model": "training_median",
    }

    report = evaluate(
        test_partition,
        selected,
        np.full(5, 0.10),
        ml_config,
        baseline_config,
    )

    assert report["test_status"] == ("REVIEW_REQUIRED")

    assert "SELECTED_BASELINE_UNDERPERFORMS_ALTERNATIVE" in report["review_reasons"]

    assert report["replacement_selected"] is False


def test_modified_baseline_prediction_rejected(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    selected = {
        **ml_selection,
        "selected_strategy": "BASELINE",
        "selected_model": "persistence",
    }

    with pytest.raises(
        ValueError,
        match="Frozen baseline predictions were modified",
    ):
        evaluate(
            test_partition,
            selected,
            test_partition.y,
            ml_config,
            baseline_config,
        )


def test_abstained_strategy(
    test_partition,
    ml_config,
    baseline_config,
):
    selected = {
        "selection_status": "ABSTAIN",
        "selected_strategy": None,
        "selected_model": None,
        "selection_reason": ("INSUFFICIENT_MATCHED_BASELINE_EVIDENCE"),
    }

    report = evaluate(
        test_partition,
        selected,
        np.full(5, np.nan),
        ml_config,
        baseline_config,
    )

    assert report["test_status"] == ("ABSTAINED_BEFORE_TEST")

    assert report["test_metrics"]["scored_examples"] == 0

    assert report["test_evaluated"] is False


def test_abstention_cannot_generate_predictions(
    test_partition,
    ml_config,
    baseline_config,
):
    selected = {
        "selection_status": "ABSTAIN",
        "selected_strategy": None,
        "selected_model": None,
        "selection_reason": "INSUFFICIENT_EVIDENCE",
    }

    with pytest.raises(ValueError):
        evaluate(
            test_partition,
            selected,
            test_partition.y,
            ml_config,
            baseline_config,
        )


def test_soil_moisture_range_violations(
    test_partition,
):
    count = count_range_violations(
        test_partition,
        np.asarray([-0.1, 0.5, 1.1, 0.0, np.nan]),
    )

    assert count == 2


def test_range_violation_requests_review(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    predictions = test_partition.y.copy()

    predictions[0] = -0.1

    report = evaluate(
        test_partition,
        ml_selection,
        predictions,
        ml_config,
        baseline_config,
    )

    assert report["physical_range_violation_count"] == 1

    assert "PREDICTIONS_OUTSIDE_BASIC_MEASUREMENT_RANGE" in report["review_reasons"]


def test_rainfall_range_violations():
    group = EnvironmentalGroup(
        sensor_instance_id="HH-RAIN-01",
        zone_id="HH-WEATHER-SITE",
        family="rainfall_amount",
        canonical_unit="mm",
        horizon_seconds=3600,
    )

    test = make_partition(
        group,
        partition="TEST",
        actual=[0.0, 0.5],
        persistence=[0.0, 0.5],
        start_hour=40,
    )

    assert (
        count_range_violations(
            test,
            np.asarray([-0.1, 0.5]),
        )
        == 1
    )


def test_negative_tilt_not_treated_as_range_violation():
    group = EnvironmentalGroup(
        sensor_instance_id="HH-TILT-25251",
        zone_id="HH-HEADSCARP",
        family="tilt",
        canonical_unit="deg",
        horizon_seconds=3600,
    )

    test = make_partition(
        group,
        partition="TEST",
        actual=[-0.1, 0.1],
        persistence=[-0.1, 0.1],
        start_hour=40,
    )

    assert (
        count_range_violations(
            test,
            np.asarray([-0.1, 0.1]),
        )
        == 0
    )


def test_frozen_training_median(
    training,
    ml_selection,
):
    result = verify_frozen_training_median(
        training,
        ml_selection,
    )

    assert result == pytest.approx(0.10)


def test_tampered_training_median_rejected(
    training,
    ml_selection,
):
    ml_selection["training_target_median"] = 0.99

    with pytest.raises(
        ValueError,
        match="Frozen training median mismatch",
    ):
        verify_frozen_training_median(
            training,
            ml_selection,
        )


def test_valid_test_separation(
    training,
    test_partition,
):
    verify_test_separation(
        training,
        test_partition,
    )


def test_row_overlap_rejected(
    training,
    group,
):
    test = make_partition(
        group,
        partition="TEST",
        actual=[0.10] * 5,
        persistence=[0.10] * 5,
        start_hour=0,
    )

    with pytest.raises(ValueError):
        verify_test_separation(
            training,
            test,
        )


def test_test_availability_boundary_rejected(
    training,
    group,
):
    test = make_partition(
        group,
        partition="TEST",
        actual=[0.30] * 2,
        persistence=[0.35] * 2,
        start_hour=5,
    )

    with pytest.raises(
        ValueError,
        match="availability leaks",
    ):
        verify_test_separation(
            training,
            test,
        )


def test_validation_cannot_be_independent_test(
    group,
):
    validation = make_partition(
        group,
        partition="VALIDATION",
        actual=[0.30],
        persistence=[0.30],
        start_hour=20,
    )

    with pytest.raises(ValueError):
        score_test_predictions(
            validation,
            validation.y,
        )


def test_reference_to_untrusted_artifact_rejected(
    ml_selection,
    test_partition,
    tmp_path,
):
    with pytest.raises(PermissionError):
        load_selected_pipeline(
            ml_selection,
            experiment_directory=tmp_path,
            test=test_partition,
            parent_dataset_sha256="a" * 64,
            split_manifest_sha256="b" * 64,
            expected_configuration={},
            trust_local_model_artifacts=False,
        )


def test_no_automatic_production_approval(
    test_partition,
    ml_selection,
    ml_config,
    baseline_config,
):
    report = evaluate(
        test_partition,
        ml_selection,
        test_partition.y,
        ml_config,
        baseline_config,
    )

    assert report["production_approval"] is False

    assert report["forecast_reliability_established"] is False

    assert report["replacement_selected"] is False


def test_prediction_records_preserve_missing_values(
    test_partition,
    ml_selection,
):
    buffer = StringIO()

    predictions = test_partition.y.copy()

    predictions[0] = np.nan

    write_test_predictions(
        buffer,
        test=test_partition,
        selection=ml_selection,
        predictions=predictions,
    )

    records = [json.loads(line) for line in buffer.getvalue().splitlines()]

    assert len(records) == 5

    assert records[0]["predicted_value"] is None

    assert records[0]["prediction_error"] is None

    assert records[1]["predicted_value"] == (test_partition.y[1])

    assert records[1]["partition"] == "TEST"


@pytest.fixture
def frozen_reports(
    group,
    ml_selection,
    ml_config,
):
    shared = {
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "test_evaluated": False,
        "production_approval": False,
        "parent_dataset_sha256": "a" * 64,
        "split_manifest_sha256": "b" * 64,
        "baseline_report_sha256": "c" * 64,
        "validation_prediction_sha256": "d" * 64,
    }

    selection = {
        **shared,
        "ml_configuration": (ml_config.model_dump()),
        "target_group_count": 1,
        "ml_selected_groups": 1,
        "baseline_selected_groups": 0,
        "abstained_groups": 0,
        "provisional_selected_groups": 1,
        "groups": [ml_selection],
    }

    ml_report = {
        **shared,
        "configuration": ml_config.model_dump(),
        "groups": [
            {
                **group.summary(),
                "candidates": [
                    {
                        "model_name": "residual_ridge",
                        "status": "FITTED",
                        "eligible_for_independent_evaluation": True,
                        "artifact_path": ("models/residual_ridge.joblib"),
                        "artifact_sha256": "a" * 64,
                        "production_approval": False,
                    }
                ],
            }
        ],
    }

    return selection, ml_report


def test_frozen_selection_valid(frozen_reports):
    selection, ml_report = frozen_reports

    validate_frozen_selection(
        selection,
        ml_report,
    )


def test_frozen_selection_identity_rejected(
    frozen_reports,
):
    selection, ml_report = frozen_reports

    selection["parent_dataset_sha256"] = "e" * 64

    with pytest.raises(ValueError):
        validate_frozen_selection(
            selection,
            ml_report,
        )


def test_frozen_artifact_identity_rejected(
    frozen_reports,
):
    selection, ml_report = frozen_reports

    selection["groups"][0]["selected_artifact_sha256"] = "e" * 64

    with pytest.raises(
        ValueError,
        match="Frozen artifact identity mismatch",
    ):
        validate_frozen_selection(
            selection,
            ml_report,
        )


def test_ineligible_frozen_model_rejected(
    frozen_reports,
):
    selection, ml_report = frozen_reports

    ml_report["groups"][0]["candidates"][0]["eligible_for_independent_evaluation"] = False

    with pytest.raises(ValueError):
        validate_frozen_selection(
            selection,
            ml_report,
        )


def test_selection_already_evaluated_rejected(
    frozen_reports,
):
    selection, ml_report = frozen_reports

    selection["test_evaluated"] = True

    with pytest.raises(ValueError):
        validate_frozen_selection(
            selection,
            ml_report,
        )


def test_independent_test_acknowledgement_required(
    tmp_path,
):
    with pytest.raises(PermissionError):
        run_independent_environmental_test(
            dataset_directory=tmp_path,
            split_directory=tmp_path,
            experiment_directory=tmp_path,
            selection_report_path=(tmp_path / "selection.json"),
            selection_sha256="a" * 64,
            output_directory=(tmp_path / "test"),
        )
