"""Independent retrospective research evaluation tests."""

from dataclasses import replace
from datetime import timedelta

import pytest
from test_c3_research_training import (
    make_research_dataset,
)

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.ml_config import (
    MLConfig,
    load_ml_config,
)
from components.c3_forecasting.ml_forecasting import (
    MLForecaster,
)
from components.c3_forecasting.research_experiment import (
    train_bound_experiment,
    verify_bound_experiment,
)
from components.c3_forecasting.research_horizon_report import (
    build_research_horizon_report,
)
from components.c3_forecasting.research_identity import (
    research_split_fingerprint,
)
from components.c3_forecasting.research_ml_training import (
    ResearchMLTrainingManager,
)
from components.c3_forecasting.research_splitter import (
    ResearchChronologicalSplitter,
)
from components.c3_forecasting.research_test_evaluator import (
    ResearchEvaluationPolicy,
    ResearchIndependentEvaluator,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)


@pytest.fixture(scope="module")
def split():

    dataset = make_research_dataset(number_of_origins=240)

    return ResearchChronologicalSplitter().split(dataset)


@pytest.fixture(scope="module")
def forecaster():

    config = load_ml_config().model_dump()

    config["enabled_models"] = ["ridge"]

    return MLForecaster(
        registry=SensorRegistry(),
        config=MLConfig.model_validate(config),
    )


@pytest.fixture(scope="module")
def baseline(forecaster):

    return BaselineForecaster(registry=forecaster.registry)


@pytest.fixture(scope="module")
def manager(forecaster, baseline):

    return ResearchMLTrainingManager(
        forecaster=forecaster,
        baseline=baseline,
    )


@pytest.fixture(scope="module")
def experiment(manager, split):

    return train_bound_experiment(
        manager,
        split,
    )


@pytest.fixture(scope="module")
def evaluator(forecaster, baseline):

    return ResearchIndependentEvaluator(
        forecaster=forecaster,
        baseline=baseline,
    )


@pytest.fixture(scope="module")
def evaluation(evaluator, experiment, split):

    return evaluator.evaluate(
        experiment,
        split,
    )


def modify_example(split, original, modified):

    dataset = replace(
        split.dataset,
        examples=tuple(modified if item == original else item for item in split.dataset.examples),
    )

    partitions = {}

    for name in ("train", "validation", "test"):
        partition = getattr(split, name)

        partitions[name] = replace(
            partition,
            examples=tuple(modified if item == original else item for item in partition.examples),
        )

    return replace(
        split,
        dataset=dataset,
        **partitions,
    )


def test_deterministic_fingerprint(split):

    first = research_split_fingerprint(split)

    second = research_split_fingerprint(split)

    assert first == second
    assert len(first) == 64


def test_changed_target_changes_fingerprint(split):

    original = split.test.examples[0]

    modified = replace(
        original,
        target_value=0.0,
    )

    changed = modify_example(
        split,
        original,
        modified,
    )

    assert research_split_fingerprint(split) != research_split_fingerprint(changed)


def test_feature_order_does_not_change_identity(split):

    original = split.train.examples[0]

    modified = replace(
        original,
        features=dict(reversed(list(original.features.items()))),
    )

    changed = modify_example(
        split,
        original,
        modified,
    )

    assert research_split_fingerprint(split) == research_split_fingerprint(changed)


def test_bound_experiment_verified(
    experiment,
    split,
):

    verify_bound_experiment(
        experiment,
        split,
    )

    assert len(experiment.model_sha256) == 1


def test_changed_dataset_rejected(
    experiment,
    split,
):

    original = split.test.examples[0]

    changed = modify_example(
        split,
        original,
        replace(original, target_value=0.0),
    )

    with pytest.raises(
        ValueError,
        match="dataset fingerprint mismatch",
    ):
        verify_bound_experiment(
            experiment,
            changed,
        )


def test_model_identity_mismatch(
    experiment,
    split,
):

    changed = replace(
        experiment,
        model_sha256=("0" * 64,),
    )

    with pytest.raises(
        ValueError,
        match="model fingerprint mismatch",
    ):
        verify_bound_experiment(
            changed,
            split,
        )


def test_only_selected_model_evaluated(evaluation):

    assert evaluation.evaluated_models == 1

    assert evaluation.evaluations[0].model_name == "ridge"


def test_independent_example_count(evaluation):

    assert evaluation.evaluations[0].metrics.total_examples == 36


def test_independent_coverage(evaluation):

    assert evaluation.evaluations[0].metrics.coverage == 1.0


def test_unique_target_count(evaluation):

    item = evaluation.evaluations[0]

    assert item.unique_targets == 36
    assert item.unique_paired_targets == 36


def test_exact_target_metrics(evaluation):

    item = evaluation.evaluations[0]

    assert item.exact_target_count == 36

    assert item.exact_target_metrics.mae == item.metrics.mae


def test_no_irregular_targets(evaluation):

    item = evaluation.evaluations[0]

    assert item.irregular_target_count == 0

    assert item.irregular_target_metrics.mae is None


def test_irregular_target_evaluation(
    split,
    manager,
    evaluator,
):

    original = split.test.examples[0]

    modified = replace(
        original,
        actual_target_at=(original.actual_target_at + timedelta(seconds=45)),
        actual_horizon_seconds=945.0,
        alignment_error_seconds=45.0,
        target_assumed_available_at=(original.target_assumed_available_at + timedelta(seconds=45)),
    )

    changed = modify_example(
        split,
        original,
        modified,
    )

    experiment = train_bound_experiment(
        manager,
        changed,
    )

    result = evaluator.evaluate(
        experiment,
        changed,
    )

    item = result.evaluations[0]

    assert item.irregular_target_count == 1
    assert item.exact_target_count == 35

    assert item.maximum_absolute_alignment_error_seconds == 45.0

    assert item.irregular_target_metrics.total_examples == 1


def test_research_gate_passes(evaluation):

    assert evaluation.passed_models == 1


def test_insufficient_test_examples(
    forecaster,
    baseline,
    experiment,
    split,
):

    evaluator = ResearchIndependentEvaluator(
        forecaster,
        baseline,
        policy=ResearchEvaluationPolicy(minimum_test_examples=1000),
    )

    result = evaluator.evaluate(
        experiment,
        split,
    )

    assert result.passed_models == 0

    assert "insufficient_test_examples" in result.evaluations[0].rejection_reasons


def test_invalid_coverage_policy():

    with pytest.raises(ValueError):
        ResearchEvaluationPolicy(minimum_coverage=1.5)


def test_no_production_approval(evaluation):

    assert evaluation.production_approval is False

    assert evaluation.evaluations[0].production_approval is False


def test_horizon_report(evaluation):

    report = build_research_horizon_report(evaluation)

    sensor = report["sensors"][0]

    assert sensor["evaluated_horizons_seconds"] == [900]

    assert sensor["passed_research_horizons_seconds"] == [900]

    assert sensor["longest_passed_horizon_seconds"] == 900


def test_failed_horizon_report(evaluation):

    failed_item = replace(
        evaluation.evaluations[0],
        passed_research_gate=False,
        rejection_reasons=("test_rejection",),
    )

    failed = replace(
        evaluation,
        evaluations=(failed_item,),
    )

    report = build_research_horizon_report(failed)

    sensor = report["sensors"][0]

    assert sensor["failed_research_horizons_seconds"] == [900]

    assert sensor["longest_passed_horizon_seconds"] is None


def test_horizons_not_operationally_approved(
    evaluation,
):

    report = build_research_horizon_report(evaluation)

    assert report["production_approval"] is False

    assert report["sensors"][0]["operationally_supported_horizons"] == []
