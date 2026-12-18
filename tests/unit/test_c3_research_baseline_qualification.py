"""Tests for independent C3 persistence qualification."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting.forecast_selection import (
    ForecastScope,
    QualificationPolicy,
)
from components.c3_forecasting.research_baseline_qualification import (
    evaluate_persistence_partition,
    qualify_research_persistence,
)


class FakeBaseline:
    """Controlled baseline predictions for unit testing."""

    def __init__(self):
        self.calls = []

    def predict(
        self,
        model_name,
        *,
        features,
        family,
        horizon_seconds,
    ):
        self.calls.append(
            {
                "model_name": model_name,
                "features": features,
                "family": family,
                "horizon_seconds": horizon_seconds,
            }
        )

        value = features.get("latest_value")

        return SimpleNamespace(
            is_available=value is not None,
            predicted_value=value,
        )


@pytest.fixture
def scope():
    return ForecastScope(
        dataset_id="research-dataset-001",
        split_id="chronological-split-001",
        zone_id="ZONE-A",
        sensor_instance_id="SM-A1",
        family="soil_moisture",
        unit="fraction",
        horizon_seconds=3600,
    )


@pytest.fixture
def policy():
    return QualificationPolicy(
        policy_version="test-policy-1.0.0",
        minimum_examples=3,
        minimum_coverage=0.75,
        maximum_mae=0.02,
        maximum_rmse=0.03,
        minimum_improvement_percent=5.0,
    )


@pytest.fixture
def baseline():
    return FakeBaseline()


@pytest.fixture
def group(scope):
    return SimpleNamespace(
        zone_id=scope.zone_id,
        sensor_instance_id=scope.sensor_instance_id,
        family=scope.family,
        canonical_unit=scope.unit,
        horizon_seconds=scope.horizon_seconds,
        dataset_version="1.0.0",
        feature_version="1.0.0",
        registry_version="1.0.0",
    )


def make_examples(
    group,
    *,
    start,
    count=4,
    prefix="validation",
    actual_value=0.30,
    predicted_value=0.29,
):
    examples = []

    for index in range(count):
        examples.append(
            SimpleNamespace(
                group=group,
                forecast_origin=(start + timedelta(hours=index)),
                target_event_id=f"{prefix}-{index}",
                target_value=actual_value,
                family=group.family,
                horizon_seconds=group.horizon_seconds,
                features={
                    "sensor__latest_value": (predicted_value),
                    "zone__rainfall": 10.0,
                },
            )
        )

    return examples


@pytest.fixture
def validation_examples(group):
    return make_examples(
        group,
        start=datetime(
            2021,
            6,
            1,
            tzinfo=UTC,
        ),
        prefix="validation",
    )


@pytest.fixture
def test_examples(group):
    return make_examples(
        group,
        start=datetime(
            2021,
            6,
            10,
            tzinfo=UTC,
        ),
        prefix="test",
    )


@pytest.fixture
def arguments(
    scope,
    policy,
    baseline,
    validation_examples,
    test_examples,
):
    return {
        "scope": scope,
        "policy": policy,
        "baseline": baseline,
        "validation_examples": validation_examples,
        "test_examples": test_examples,
        "model_id": "persistence-v1",
    }


def test_successful_persistence_qualification(
    arguments,
):
    result = qualify_research_persistence(**arguments)

    assert result.decision.status == ("RESEARCH_QUALIFIED")

    assert result.decision.selected_method == ("PERSISTENCE")

    assert result.decision.selected_model_id == ("persistence-v1")


def test_validation_metrics(arguments):
    result = qualify_research_persistence(**arguments)

    assert result.validation.mae == pytest.approx(0.01)

    assert result.validation.rmse == pytest.approx(0.01)


def test_independent_metrics(arguments):
    result = qualify_research_persistence(**arguments)

    assert result.independent_test.mae == (pytest.approx(0.01))

    assert result.independent_test.coverage == (pytest.approx(1.0))


def test_expected_examples(arguments):
    result = qualify_research_persistence(**arguments)

    assert result.validation.expected_examples == 4

    assert result.validation.scored_examples == 4


def test_unique_target_count(arguments):
    result = qualify_research_persistence(**arguments)

    assert result.validation.unique_targets == 4


def test_unique_origin_count(arguments):
    result = qualify_research_persistence(**arguments)

    assert result.validation.unique_origins == 4


def test_prediction_uses_sensor_features_only(
    arguments,
    baseline,
):
    qualify_research_persistence(**arguments)

    assert baseline.calls[0]["features"] == {
        "latest_value": 0.29,
    }


def test_persistence_model_called(
    arguments,
    baseline,
):
    qualify_research_persistence(**arguments)

    assert len(baseline.calls) == 8

    assert all(call["model_name"] == "persistence" for call in baseline.calls)


def test_zero_measurement_is_valid(
    arguments,
):
    for item in arguments["validation_examples"]:
        item.target_value = 0.0

        item.features["sensor__latest_value"] = 0.0

    result = qualify_research_persistence(**arguments)

    assert result.validation.scored_examples == 4

    assert result.validation.mae == 0.0


def test_partial_prediction_coverage(
    arguments,
):
    arguments["validation_examples"][0].features["sensor__latest_value"] = None

    result = qualify_research_persistence(**arguments)

    assert result.validation.coverage == (pytest.approx(0.75))

    assert result.validation.scored_examples == 3

    assert result.decision.selected_method == ("PERSISTENCE")


def test_insufficient_prediction_coverage(
    arguments,
):
    for item in arguments["validation_examples"][:2]:
        item.features["sensor__latest_value"] = None

    result = qualify_research_persistence(**arguments)

    assert result.decision.status == "UNAVAILABLE"

    assert "insufficient_coverage" in result.validation.issues


def test_all_predictions_unavailable(
    arguments,
):
    for item in arguments["test_examples"]:
        item.features["sensor__latest_value"] = None

    result = qualify_research_persistence(**arguments)

    assert result.independent_test.mae is None

    assert result.independent_test.coverage == 0.0

    assert result.decision.status == "UNAVAILABLE"


def test_missing_validation_partition(
    arguments,
):
    arguments["validation_examples"] = []

    result = qualify_research_persistence(**arguments)

    assert result.decision.status == "UNAVAILABLE"

    assert "empty_evaluation_partition" in result.validation.issues


def test_missing_independent_partition(
    arguments,
):
    arguments["test_examples"] = []

    result = qualify_research_persistence(**arguments)

    assert result.decision.status == "UNAVAILABLE"


def test_high_validation_error(
    arguments,
):
    for item in arguments["validation_examples"]:
        item.features["sensor__latest_value"] = 0.10

    result = qualify_research_persistence(**arguments)

    assert result.decision.status == "UNAVAILABLE"

    assert "validation_maximum_mae_exceeded" in result.decision.baseline_rejection_reasons


def test_high_independent_error(
    arguments,
):
    for item in arguments["test_examples"]:
        item.features["sensor__latest_value"] = 0.10

    result = qualify_research_persistence(**arguments)

    assert result.decision.status == "UNAVAILABLE"

    assert "independent_test_maximum_mae_exceeded" in result.decision.baseline_rejection_reasons


def test_duplicate_examples_rejected(
    arguments,
):
    examples = arguments["validation_examples"]

    examples.append(examples[0])

    with pytest.raises(
        ValueError,
        match="Duplicate",
    ):
        qualify_research_persistence(**arguments)


def test_overlapping_chronological_origins(
    arguments,
):
    arguments["test_examples"][0].forecast_origin = arguments["validation_examples"][
        0
    ].forecast_origin

    with pytest.raises(
        ValueError,
        match="origins overlap",
    ):
        qualify_research_persistence(**arguments)


def test_overlapping_observation_targets(
    arguments,
):
    arguments["test_examples"][0].target_event_id = arguments["validation_examples"][
        0
    ].target_event_id

    with pytest.raises(
        ValueError,
        match="target observations overlap",
    ):
        qualify_research_persistence(**arguments)


def test_insufficient_unique_targets(
    arguments,
):
    for item in arguments["validation_examples"]:
        item.target_event_id = "same-target"

    result = qualify_research_persistence(**arguments)

    assert "insufficient_unique_targets" in result.validation.issues

    assert result.decision.status == "UNAVAILABLE"


def test_insufficient_unique_origins(
    arguments,
):
    common_origin = arguments["validation_examples"][0].forecast_origin

    for item in arguments["validation_examples"]:
        item.forecast_origin = common_origin

    result = qualify_research_persistence(**arguments)

    assert "insufficient_unique_origins" in result.validation.issues


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("zone_id", "ZONE-B"),
        ("sensor_instance_id", "SM-B1"),
        ("family", "temperature"),
        ("canonical_unit", "percent"),
        ("horizon_seconds", 7200),
    ],
)
def test_scope_mismatch(
    arguments,
    group,
    field,
    value,
):
    setattr(
        group,
        field,
        value,
    )

    with pytest.raises(
        ValueError,
        match="scope mismatch",
    ):
        qualify_research_persistence(**arguments)


def test_mixed_group_versions(
    arguments,
    group,
):
    other_group = SimpleNamespace(**vars(group))

    other_group.feature_version = "2.0.0"

    arguments["validation_examples"][0].group = other_group

    with pytest.raises(
        ValueError,
        match="Mixed research",
    ):
        qualify_research_persistence(**arguments)


def test_deterministic_target_digest(
    arguments,
):
    first = qualify_research_persistence(**arguments)

    arguments["validation_examples"].reverse()

    second = qualify_research_persistence(**arguments)

    assert first.validation.target_set_id == (second.validation.target_set_id)


def test_distinct_partition_digests(
    arguments,
):
    result = qualify_research_persistence(**arguments)

    assert result.validation.target_set_id != (result.independent_test.target_set_id)


def test_invalid_prediction(
    arguments,
):
    arguments["validation_examples"][0].features["sensor__latest_value"] = float("inf")

    with pytest.raises(
        ValueError,
        match="Invalid available",
    ):
        qualify_research_persistence(**arguments)


def test_invalid_actual_value(
    arguments,
):
    arguments["validation_examples"][0].target_value = float("nan")

    with pytest.raises(
        ValueError,
        match="Non-finite research target",
    ):
        qualify_research_persistence(**arguments)


def test_naive_forecast_origin(arguments):
    arguments["validation_examples"][0].forecast_origin = datetime(2021, 6, 1)

    with pytest.raises(
        ValueError,
        match="timezone-aware",
    ):
        qualify_research_persistence(**arguments)


def test_partition_evidence_identity(
    arguments,
):
    result = evaluate_persistence_partition(
        examples=arguments["validation_examples"],
        baseline=arguments["baseline"],
        scope=arguments["scope"],
        policy=arguments["policy"],
        phase="VALIDATION",
        model_id="persistence-v1",
    )

    assert result.evidence is not None

    assert result.evidence.phase == "VALIDATION"

    assert result.evidence.method == "PERSISTENCE"

    assert result.evidence.model_id == "persistence-v1"


def test_serializable_qualification_summary(
    arguments,
):
    result = qualify_research_persistence(**arguments)

    encoded = json.dumps(
        result.summary(),
        allow_nan=False,
    )

    decoded = json.loads(encoded)

    assert decoded["assessment_context"] == ("RETROSPECTIVE")

    assert decoded["production_approval"] is False


def test_no_production_approval(
    arguments,
):
    result = qualify_research_persistence(**arguments)

    assert result.decision.production_approval is False
