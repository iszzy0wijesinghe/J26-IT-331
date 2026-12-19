"""Tests for multivariate environmental baseline evaluation."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest

from components.c3_forecasting.environmental_baseline_evaluator import (
    EnvironmentalBaselineConfig,
    assess_baseline_coverage,
    calculate_improvement_percent,
    evaluate_baseline_group,
    evaluate_baseline_partition,
    evaluate_environmental_baselines,
    load_environmental_baseline_config,
    score_predictions,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    EnvironmentalPartition,
)

START = datetime(
    2021,
    1,
    1,
    tzinfo=UTC,
)


@pytest.fixture
def config():
    return EnvironmentalBaselineConfig(
        minimum_examples=1,
        minimum_unique_actual_targets=1,
        minimum_unique_forecast_origins=1,
        minimum_coverage=0.50,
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


def score(
    actual,
    predicted,
    *,
    actual_ids=None,
    forecast_origins=None,
    evaluation_mask=None,
):
    count = len(actual)

    if actual_ids is None:
        actual_ids = tuple(f"actual-{index}" for index in range(count))

    if forecast_origins is None:
        forecast_origins = tuple(START + timedelta(hours=index) for index in range(count))

    return score_predictions(
        np.asarray(actual, dtype=float),
        np.asarray(predicted, dtype=float),
        actual_ids=actual_ids,
        forecast_origins=forecast_origins,
        evaluation_mask=evaluation_mask,
    )


def make_partition(
    group,
    *,
    partition,
    values,
    persistence,
    start_hour,
):
    count = len(values)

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
            values,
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
        values=[1.0, 3.0],
        persistence=[1.5, 2.0],
        start_hour=0,
    )


@pytest.fixture
def validation(group):
    return make_partition(
        group,
        partition="VALIDATION",
        values=[2.0, 4.0, 6.0],
        persistence=[2.0, np.nan, 4.0],
        start_hour=10,
    )


def test_default_baseline_configuration():
    config = load_environmental_baseline_config()

    assert config.minimum_examples == 20

    assert config.minimum_unique_actual_targets == 20

    assert config.minimum_coverage == 0.90


@pytest.mark.parametrize(
    "minimum",
    [
        0,
        -1,
        True,
        1.5,
    ],
)
def test_invalid_minimum_examples(minimum):
    with pytest.raises(ValueError):
        EnvironmentalBaselineConfig(minimum_examples=minimum)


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
def test_invalid_coverage(coverage):
    with pytest.raises(ValueError):
        EnvironmentalBaselineConfig(minimum_coverage=coverage)


def test_mae_calculation():
    result = score(
        [1.0, 2.0, 3.0],
        [2.0, 2.0, 1.0],
    )

    assert result["mae"] == pytest.approx(1.0)


def test_rmse_calculation():
    result = score(
        [1.0, 2.0, 3.0],
        [2.0, 2.0, 1.0],
    )

    assert result["rmse"] == pytest.approx(np.sqrt(5.0 / 3.0))


def test_bias_calculation():
    result = score(
        [1.0, 2.0, 3.0],
        [2.0, 2.0, 1.0],
    )

    assert result["bias"] == pytest.approx(-1.0 / 3.0)


def test_median_absolute_error():
    result = score(
        [1.0, 2.0, 3.0],
        [2.0, 2.0, 1.0],
    )

    assert result["median_absolute_error"] == pytest.approx(1.0)


def test_p90_absolute_error():
    result = score(
        [1.0, 2.0, 3.0],
        [2.0, 2.0, 1.0],
    )

    assert result["p90_absolute_error"] == pytest.approx(1.8)


def test_maximum_absolute_error():
    result = score(
        [1.0, 2.0, 3.0],
        [2.0, 2.0, 1.0],
    )

    assert result["maximum_absolute_error"] == pytest.approx(2.0)


def test_missing_predictions():
    result = score(
        [1.0, 2.0, 3.0],
        [1.0, np.nan, 3.0],
    )

    assert result["scored_examples"] == 2
    assert result["unscored_examples"] == 1

    assert result["coverage"] == pytest.approx(2.0 / 3.0)

    assert result["mae"] == 0.0


def test_all_predictions_missing():
    result = score(
        [1.0, 2.0],
        [np.nan, np.nan],
    )

    assert result["coverage"] == 0.0
    assert result["scored_examples"] == 0

    assert result["mae"] is None
    assert result["rmse"] is None


def test_empty_dataset():
    result = score([], [])

    assert result["total_examples"] == 0
    assert result["coverage"] == 0.0
    assert result["mae"] is None


def test_zero_actual_value():
    result = score(
        [0.0, 0.0],
        [0.0, 1.0],
    )

    assert result["mae"] == pytest.approx(0.5)


def test_mismatched_prediction_dimensions():
    with pytest.raises(ValueError):
        score(
            [1.0, 2.0],
            [1.0],
        )


def test_invalid_actual_value():
    with pytest.raises(ValueError):
        score(
            [1.0, np.nan],
            [1.0, 2.0],
        )


def test_infinite_prediction_rejected():
    with pytest.raises(ValueError):
        score(
            [1.0, 2.0],
            [1.0, np.inf],
        )


def test_actual_identity_dimensions():
    with pytest.raises(ValueError):
        score(
            [1.0, 2.0],
            [1.0, 2.0],
            actual_ids=("actual-1",),
        )


def test_unique_actual_target_count():
    result = score(
        [1.0, 1.0, 2.0],
        [1.0, 1.0, 2.0],
        actual_ids=(
            "actual-1",
            "actual-1",
            "actual-2",
        ),
    )

    assert result["unique_actual_targets"] == 2


def test_unique_forecast_origin_count():
    result = score(
        [1.0, 1.0],
        [1.0, 1.0],
        forecast_origins=(
            START,
            START,
        ),
    )

    assert result["unique_forecast_origins"] == 1


def test_common_comparison_mask():
    result = score(
        [1.0, 2.0, 3.0],
        [1.0, 100.0, 3.0],
        evaluation_mask=np.asarray([True, False, True]),
    )

    assert result["mae"] == 0.0
    assert result["scored_examples"] == 2


def test_invalid_comparison_mask():
    with pytest.raises(ValueError):
        score(
            [1.0, 2.0],
            [1.0, 2.0],
            evaluation_mask=np.asarray([1, 0]),
        )


def test_improvement_calculation():
    result = calculate_improvement_percent(
        candidate_mae=0.5,
        reference_mae=1.0,
    )

    assert result == pytest.approx(50.0)


def test_negative_improvement():
    result = calculate_improvement_percent(
        candidate_mae=2.0,
        reference_mae=1.0,
    )

    assert result == pytest.approx(-100.0)


def test_zero_reference_mae():
    result = calculate_improvement_percent(
        candidate_mae=0.0,
        reference_mae=0.0,
    )

    assert result is None


def test_missing_reference_mae():
    result = calculate_improvement_percent(
        candidate_mae=0.1,
        reference_mae=None,
    )

    assert result is None


def test_research_evidence_policy_pass(config):
    metrics = score(
        [1.0, 2.0],
        [1.0, 2.0],
    )

    result = assess_baseline_coverage(
        metrics,
        config=config,
    )

    assert result["eligible_for_research_comparison"] is True

    assert result["production_approval"] is False

    assert result["forecast_reliability_established"] is False


def test_insufficient_coverage():
    config = EnvironmentalBaselineConfig(
        minimum_examples=1,
        minimum_unique_actual_targets=1,
        minimum_unique_forecast_origins=1,
        minimum_coverage=0.90,
    )

    metrics = score(
        [1.0, 2.0],
        [1.0, np.nan],
    )

    result = assess_baseline_coverage(
        metrics,
        config=config,
    )

    assert result["eligible_for_research_comparison"] is False

    assert "INSUFFICIENT_COVERAGE" in result["reasons"]


def test_repeated_actuals_not_independent():
    config = EnvironmentalBaselineConfig(
        minimum_examples=2,
        minimum_unique_actual_targets=2,
        minimum_unique_forecast_origins=1,
        minimum_coverage=1.0,
    )

    metrics = score(
        [1.0, 1.0],
        [1.0, 1.0],
        actual_ids=(
            "same-actual",
            "same-actual",
        ),
    )

    result = assess_baseline_coverage(
        metrics,
        config=config,
    )

    assert "INSUFFICIENT_UNIQUE_ACTUAL_TARGETS" in result["reasons"]


def test_training_median_fitted_only_on_training(
    training,
    validation,
    config,
):
    report = evaluate_baseline_group(
        training,
        validation,
        config=config,
    )

    assert report["training_target_median"] == pytest.approx(2.0)

    assert report["validation"]["training_median"]["mae"] == pytest.approx(2.0)


def test_validation_persistence_mae(
    training,
    validation,
    config,
):
    report = evaluate_baseline_group(
        training,
        validation,
        config=config,
    )

    assert report["validation"]["persistence"]["mae"] == pytest.approx(1.0)


def test_matched_baseline_comparison(
    training,
    validation,
    config,
):
    report = evaluate_baseline_group(
        training,
        validation,
        config=config,
    )

    comparison = report["validation"]["matched_comparison"]

    assert comparison["common_examples"] == 2

    assert comparison["persistence"]["mae"] == pytest.approx(1.0)

    assert comparison["training_median"]["mae"] == pytest.approx(2.0)

    assert comparison["persistence_improvement_percent"] == pytest.approx(50.0)


def test_test_partition_rejected(group, config):
    test_partition = make_partition(
        group,
        partition="TEST",
        values=[1.0],
        persistence=[1.0],
        start_hour=20,
    )

    with pytest.raises(ValueError):
        evaluate_baseline_partition(
            test_partition,
            training_median=1.0,
            config=config,
        )


def test_overlapping_partitions_rejected(
    training,
    group,
    config,
):
    validation = make_partition(
        group,
        partition="VALIDATION",
        values=[1.0, 2.0],
        persistence=[1.0, 2.0],
        start_hour=0,
    )

    with pytest.raises(ValueError):
        evaluate_baseline_group(
            training,
            validation,
            config=config,
        )


def test_group_mismatch_rejected(
    training,
    group,
    config,
):
    other_group = EnvironmentalGroup(
        sensor_instance_id="HH-SM-06",
        zone_id=group.zone_id,
        family=group.family,
        canonical_unit=group.canonical_unit,
        horizon_seconds=group.horizon_seconds,
    )

    validation = make_partition(
        other_group,
        partition="VALIDATION",
        values=[1.0],
        persistence=[1.0],
        start_hour=10,
    )

    with pytest.raises(ValueError):
        evaluate_baseline_group(
            training,
            validation,
            config=config,
        )


def test_training_availability_leakage_rejected(
    group,
    config,
):
    training = make_partition(
        group,
        partition="TRAINING",
        values=[1.0, 2.0],
        persistence=[1.0, 2.0],
        start_hour=0,
    )

    validation = make_partition(
        group,
        partition="VALIDATION",
        values=[3.0],
        persistence=[3.0],
        start_hour=2,
    )

    with pytest.raises(
        ValueError,
        match="availability leaks",
    ):
        evaluate_baseline_group(
            training,
            validation,
            config=config,
        )


def test_dataset_with_test_access_rejected(config):
    dataset = SimpleNamespace(test_access_enabled=True)

    with pytest.raises(ValueError):
        evaluate_environmental_baselines(
            dataset,
            config=config,
        )


def test_full_baseline_report(
    group,
    training,
    validation,
    config,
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

        raise AssertionError("Independent test must not be requested")

    dataset = SimpleNamespace(
        test_access_enabled=False,
        groups=(group,),
        group_count=1,
        feature_count=1,
        parent_dataset_sha256="a" * 64,
        split_manifest_sha256="b" * 64,
        boundary_summary={},
        get_partition=get_partition,
    )

    report = evaluate_environmental_baselines(
        dataset,
        config=config,
    )

    assert report["status"] == "COMPLETED"
    assert report["target_group_count"] == 1
    assert report["training_examples"] == 2
    assert report["validation_examples"] == 3

    assert report["validation_persistence_scored"] == 2

    assert report["validation_eligible_groups"] == 1

    assert report["test_evaluated"] is False
    assert report["production_approval"] is False

    assert report["forecast_reliability_established"] is False
