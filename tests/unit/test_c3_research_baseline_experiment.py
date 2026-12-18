"""Tests for the C3 real-data baseline experiment engine."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting import (
    research_baseline_experiment as experiment,
)
from components.c3_forecasting.forecast_selection import (
    QualificationPolicy,
)


@dataclass(frozen=True)
class FakeGroup:
    zone_id: str = "ZONE-A"

    sensor_instance_id: str = "SM-A1"

    family: str = "soil_moisture"

    canonical_unit: str = "fraction"

    horizon_seconds: int = 3600

    source_origin: str = "EXTERNAL"

    dataset_version: str = "1.0.0"

    feature_version: str = "1.0.0"

    registry_version: str = "1.0.0"

    calibration_version: str = "1.0.0"

    cross_sensor_version: str = "1.0.0"


class FakeBaseline:
    """Persistence forecaster for controlled integration tests."""

    def __init__(self):
        self.config = SimpleNamespace(
            enabled_models=("persistence",),
            model_dump=lambda **kwargs: {
                "baseline_version": "1.0.0",
                "enabled_models": ["persistence"],
            },
        )

        self.registry = SimpleNamespace(config=SimpleNamespace())

    def predict(
        self,
        model_name,
        *,
        features,
        family,
        horizon_seconds,
    ):
        value = features.get("latest_value")

        return SimpleNamespace(
            is_available=value is not None,
            predicted_value=value,
        )


def make_examples(
    group,
    prefix,
    start,
    *,
    count=4,
    predicted_value=0.29,
):
    return [
        SimpleNamespace(
            group=group,
            forecast_origin=(start + timedelta(hours=index)),
            target_event_id=(f"{prefix}-{index}"),
            target_value=0.30,
            family=group.family,
            horizon_seconds=group.horizon_seconds,
            features={
                "sensor__latest_value": (predicted_value),
            },
        )
        for index in range(count)
    ]


@pytest.fixture
def policy():
    return QualificationPolicy(
        policy_version="test-policy-v1",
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
def split(monkeypatch):
    group = FakeGroup()

    validation = make_examples(
        group,
        "validation",
        datetime(
            2021,
            6,
            1,
            tzinfo=UTC,
        ),
    )

    test = make_examples(
        group,
        "test",
        datetime(
            2021,
            6,
            10,
            tzinfo=UTC,
        ),
    )

    dataset = SimpleNamespace(
        dataset_version="1.0.0",
        registry_sha256="registry-001",
        dataset_ids=("dataset-001",),
        source_file_hashes=("source-001",),
        examples=validation + test,
    )

    result = SimpleNamespace(
        dataset=dataset,
        validation=SimpleNamespace(examples=validation),
        test=SimpleNamespace(examples=test),
    )

    monkeypatch.setattr(
        experiment,
        "ResearchMLInput",
        lambda item: item,
    )

    monkeypatch.setattr(
        experiment,
        "configuration_digest",
        lambda value: "registry-001",
    )

    monkeypatch.setattr(
        experiment,
        "research_split_fingerprint",
        lambda value: "split-001",
    )

    monkeypatch.setattr(
        experiment,
        "examples_fingerprint",
        lambda value: "examples-001",
    )

    return result


@pytest.fixture
def arguments(
    split,
    baseline,
    policy,
):
    return {
        "split": split,
        "baseline": baseline,
        "policies": {
            ("soil_moisture", "fraction"): policy,
        },
    }


def test_successful_baseline_experiment(
    arguments,
):
    report = experiment.evaluate_research_baseline(**arguments)

    assert report["total_groups"] == 1

    assert report["qualified_groups"] == 1

    assert report["unavailable_groups"] == 0


def test_qualified_method(arguments):
    report = experiment.evaluate_research_baseline(**arguments)

    result = report["group_results"][0]

    assert result["decision"]["selected_method"] == ("PERSISTENCE")


def test_sensor_capability_report(arguments):
    report = experiment.evaluate_research_baseline(**arguments)

    sensor = report["sensor_capabilities"][0]

    assert sensor["qualified_research_horizons_seconds"] == [3600]

    assert sensor["longest_qualified_horizon_seconds"] == (3600)


def test_metrics_preserved(arguments):
    report = experiment.evaluate_research_baseline(**arguments)

    horizon = report["sensor_capabilities"][0]["horizon_results"][0]

    assert horizon["test_mae"] == pytest.approx(0.01)

    assert horizon["test_coverage"] == (pytest.approx(1.0))


def test_group_without_test_is_unavailable(
    arguments,
    split,
):
    split.test.examples = []

    report = experiment.evaluate_research_baseline(**arguments)

    assert report["total_groups"] == 1

    assert report["qualified_groups"] == 0

    assert report["unavailable_groups"] == 1


def test_group_without_validation_is_unavailable(
    arguments,
    split,
):
    split.validation.examples = []

    report = experiment.evaluate_research_baseline(**arguments)

    assert report["unavailable_groups"] == 1


def test_unavailable_group_remains_visible(
    arguments,
    split,
):
    group = FakeGroup(sensor_instance_id="SM-A2")

    extra_examples = make_examples(
        group,
        "extra",
        datetime(
            2021,
            5,
            1,
            tzinfo=UTC,
        ),
    )

    split.dataset.examples.extend(extra_examples)

    report = experiment.evaluate_research_baseline(**arguments)

    assert report["total_groups"] == 2

    assert report["qualified_groups"] == 1

    assert report["unavailable_groups"] == 1


def test_multiple_horizons(
    arguments,
    split,
):
    group = FakeGroup(horizon_seconds=21600)

    validation = make_examples(
        group,
        "validation-six-hours",
        datetime(
            2021,
            6,
            1,
            tzinfo=UTC,
        ),
    )

    test = make_examples(
        group,
        "test-six-hours",
        datetime(
            2021,
            6,
            10,
            tzinfo=UTC,
        ),
    )

    split.validation.examples.extend(validation)

    split.test.examples.extend(test)

    split.dataset.examples.extend(validation + test)

    report = experiment.evaluate_research_baseline(**arguments)

    sensor = report["sensor_capabilities"][0]

    assert report["total_groups"] == 2

    assert sensor["qualified_research_horizons_seconds"] == [
        3600,
        21600,
    ]

    assert sensor["longest_qualified_horizon_seconds"] == (21600)


def test_no_invented_intermediate_horizons(
    arguments,
):
    report = experiment.evaluate_research_baseline(**arguments)

    sensor = report["sensor_capabilities"][0]

    assert sensor["evaluated_horizons_seconds"] == [3600]

    assert 1800 not in sensor["qualified_research_horizons_seconds"]


def test_missing_policy_rejected(arguments):
    arguments["policies"] = {}

    with pytest.raises(
        ValueError,
        match="Missing qualification policy",
    ):
        experiment.evaluate_research_baseline(**arguments)


def test_registry_mismatch(
    arguments,
    split,
):
    split.dataset.registry_sha256 = "different-registry"

    with pytest.raises(
        ValueError,
        match="registry snapshot mismatch",
    ):
        experiment.evaluate_research_baseline(**arguments)


def test_disabled_persistence(
    arguments,
    baseline,
):
    baseline.config.enabled_models = ()

    with pytest.raises(
        ValueError,
        match="Persistence forecasting is disabled",
    ):
        experiment.evaluate_research_baseline(**arguments)


def test_split_identity_preserved(arguments):
    report = experiment.evaluate_research_baseline(**arguments)

    assert report["split_sha256"] == "split-001"

    assert report["group_results"][0]["scope"]["split_id"] == "split-001"


def test_dataset_identity_generated(arguments):
    report = experiment.evaluate_research_baseline(**arguments)

    assert len(report["dataset_sha256"]) == 64


def test_policy_identity_preserved(
    arguments,
    policy,
):
    report = experiment.evaluate_research_baseline(**arguments)

    result = report["group_results"][0]

    assert result["policy"]["policy_version"] == (policy.policy_version)

    assert len(result["policy_sha256"]) == 64


def test_baseline_identity_generated(
    arguments,
):
    report = experiment.evaluate_research_baseline(**arguments)

    assert report["baseline_model_id"].startswith("persistence:")


def test_deterministic_report(arguments):
    first = experiment.evaluate_research_baseline(**arguments)

    second = experiment.evaluate_research_baseline(**arguments)

    assert first == second


def test_no_automatic_operational_qualification(
    arguments,
):
    report = experiment.evaluate_research_baseline(**arguments)

    assert report["production_approval"] is False

    sensor = report["sensor_capabilities"][0]

    assert sensor["production_approval"] is False

    assert sensor["operationally_supported_horizons"] == []


def test_duplicate_capability_horizons(
    arguments,
):
    report = experiment.evaluate_research_baseline(**arguments)

    result = report["group_results"][0]

    with pytest.raises(
        ValueError,
        match="Duplicate sensor capability horizon",
    ):
        experiment.build_sensor_capability_report([result, result])
