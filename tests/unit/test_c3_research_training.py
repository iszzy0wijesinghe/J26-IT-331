"""Tests for retrospective C3 splitting and ML training."""

from dataclasses import replace
from datetime import timedelta

import pytest

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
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
)
from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.research_dataset import (
    ResearchTrainingDataset,
    ResearchTrainingExample,
)
from components.c3_forecasting.research_ml_adapter import (
    ResearchMLInput,
)
from components.c3_forecasting.research_ml_training import (
    ResearchMLTrainingManager,
)
from components.c3_forecasting.research_splitter import (
    ResearchChronologicalSplitter,
    validate_research_split,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)
from shared.enums import SourceOrigin


def make_research_dataset(number_of_origins=120):
    """Artificial fixture exercising the research interface."""

    registry = SensorRegistry()

    registry_hash = configuration_digest(registry.config)

    demo = generate_demo_dataset(
        number_of_origins=number_of_origins,
        random_seed=42,
    )

    examples = []

    for item in demo.examples:
        origin = item.forecast_origin
        requested_at = item.target_at

        examples.append(
            ResearchTrainingExample(
                zone_id=item.zone_id,
                sensor_instance_id=(item.sensor_instance_id),
                family=item.family,
                canonical_unit=item.canonical_unit,
                forecast_origin=origin,
                history_start=(origin - timedelta(days=7)),
                requested_target_at=requested_at,
                actual_target_at=requested_at,
                requested_horizon_seconds=(item.horizon_seconds),
                actual_horizon_seconds=float(item.horizon_seconds),
                alignment_error_seconds=0.0,
                target_search_mature_at=(requested_at + timedelta(seconds=120)),
                target_assumed_available_at=(requested_at),
                target_imported_at=(demo.label_cutoff + timedelta(days=1)),
                target_value=item.target_value,
                features=dict(item.features),
                input_observation_ids=(item.input_event_ids),
                target_observation_id=(item.target_event_id),
                target_dataset_id=("ARTIFICIAL-RESEARCH-FIXTURE"),
                target_source_file_sha256="a" * 64,
                feature_version="replay-test-v1",
                registry_version=registry.version,
                calibration_version=(item.calibration_version),
                cross_sensor_version="1.0.0",
                replay_policy_sha256="b" * 64,
                feature_config_sha256="c" * 64,
                registry_sha256=registry_hash,
            )
        )

    return ResearchTrainingDataset(
        label_cutoff=demo.label_cutoff,
        examples=tuple(examples),
        dataset_ids=("ARTIFICIAL-RESEARCH-FIXTURE",),
        source_file_hashes=("a" * 64,),
        replay_policy_sha256="b" * 64,
        feature_config_sha256="c" * 64,
        registry_sha256=registry_hash,
        skipped_reasons={},
    )


@pytest.fixture(scope="module")
def dataset():
    return make_research_dataset()


@pytest.fixture(scope="module")
def split(dataset):
    return ResearchChronologicalSplitter().split(dataset)


@pytest.fixture(scope="module")
def manager():
    registry = SensorRegistry()

    data = load_ml_config().model_dump()

    data.update(
        {
            "enabled_models": ["ridge"],
            "minimum_training_examples": 10,
            "minimum_training_origins": 10,
            "minimum_validation_examples": 5,
            "minimum_validation_origins": 5,
        }
    )

    return ResearchMLTrainingManager(
        forecaster=MLForecaster(
            registry=registry,
            config=MLConfig.model_validate(data),
        ),
        baseline=BaselineForecaster(registry=registry),
    )


@pytest.fixture(scope="module")
def training_result(manager, split):
    return manager.train(split)


def test_split_counts(split):
    assert split.train.total_examples == 84
    assert split.validation.total_examples == 18
    assert split.test.total_examples == 18


def test_chronological_order(split):
    assert max(item.forecast_origin for item in split.train.examples) < min(
        item.forecast_origin for item in split.validation.examples
    )

    assert max(item.forecast_origin for item in split.validation.examples) < min(
        item.forecast_origin for item in split.test.examples
    )


def test_example_accounting(split):
    assert split.total_retained + split.total_purged == split.dataset.total_examples


def test_training_target_maturity_purged(dataset):
    examples = list(dataset.examples)

    examples[83] = replace(
        examples[83],
        target_search_mature_at=(examples[84].forecast_origin + timedelta(seconds=1)),
    )

    modified = replace(
        dataset,
        examples=tuple(examples),
    )

    result = ResearchChronologicalSplitter().split(modified)

    assert result.train.total_examples == 83

    assert any(item.reason == "training_boundary_overlap" for item in result.purged)


def test_validation_target_maturity_purged(dataset):
    examples = list(dataset.examples)

    examples[101] = replace(
        examples[101],
        target_search_mature_at=(examples[102].forecast_origin + timedelta(seconds=1)),
    )

    modified = replace(
        dataset,
        examples=tuple(examples),
    )

    result = ResearchChronologicalSplitter().split(modified)

    assert result.validation.total_examples == 17

    assert any(item.reason == "validation_boundary_overlap" for item in result.purged)


def test_cross_partition_target_reuse_purged(dataset):
    examples = list(dataset.examples)

    # Deliberately inject an inconsistent reused
    # identity to exercise defensive split checks.

    examples[0] = replace(
        examples[0],
        target_observation_id=(examples[102].target_observation_id),
    )

    modified = replace(
        dataset,
        examples=tuple(examples),
    )

    result = ResearchChronologicalSplitter().split(modified)

    assert any(item.reason == "cross_partition_target_reuse" for item in result.purged)


def test_target_separation(split):
    partitions = (
        split.train,
        split.validation,
        split.test,
    )

    seen = set()

    for partition in partitions:
        targets = {item.target_observation_id for item in partition.examples}

        assert not (targets & seen)

        seen.update(targets)


def test_insufficient_origins(dataset):
    modified = replace(
        dataset,
        examples=dataset.examples[:2],
    )

    with pytest.raises(ValueError):
        ResearchChronologicalSplitter().split(modified)


def test_invalid_partition_rejected(split):
    modified = replace(
        split,
        test=replace(
            split.test,
            examples=(split.train.examples[0],),
        ),
    )

    with pytest.raises(ValueError):
        validate_research_split(modified)


def test_research_adapter_preserves_source(dataset):
    item = ResearchMLInput(dataset.examples[0])

    assert item.source_origin == SourceOrigin.EXTERNAL

    assert not hasattr(
        item,
        "target_stored_at",
    )


def test_adapter_preserves_horizon(dataset):
    item = ResearchMLInput(dataset.examples[0])

    assert item.horizon_seconds == 900

    assert item.group.horizon_seconds == 900


def test_adapter_policy_identity(dataset):
    example = dataset.examples[0]

    first = ResearchMLInput(example)

    second = ResearchMLInput(
        replace(
            example,
            replay_policy_sha256="d" * 64,
        )
    )

    assert first.group.dataset_version != second.group.dataset_version


def test_adapter_excludes_alignment_metadata(dataset):
    item = ResearchMLInput(dataset.examples[0])

    assert "actual_horizon_seconds" not in item.features

    assert "alignment_error_seconds" not in item.features

    assert "target_value" not in item.features


def test_research_model_trained(training_result):
    assert training_result.trained_models == 1

    assert len(training_result.groups) == 1


def test_research_candidate_selected(training_result):
    assert training_result.selected_models == 1

    selected = training_result.groups[0].selected_candidate

    assert selected.model.model_name == "ridge"


def test_common_validation_coverage(training_result):
    selected = training_result.groups[0].selected_candidate

    assert selected.common_target_count == 18

    assert selected.common_target_coverage == 1.0


def test_no_production_approval(training_result):
    assert training_result.production_approval is False

    assert training_result.assessment_context == "RETROSPECTIVE"


def test_test_values_do_not_change_selection(
    manager,
    split,
):
    modified_test = tuple(
        replace(
            item,
            target_value=0.0,
        )
        for item in split.test.examples
    )

    replacements = {
        (
            item.zone_id,
            item.sensor_instance_id,
            item.forecast_origin,
            item.requested_horizon_seconds,
        ): item
        for item in modified_test
    }

    modified_dataset = replace(
        split.dataset,
        examples=tuple(
            replacements.get(
                (
                    item.zone_id,
                    item.sensor_instance_id,
                    item.forecast_origin,
                    item.requested_horizon_seconds,
                ),
                item,
            )
            for item in split.dataset.examples
        ),
    )

    modified_split = replace(
        split,
        dataset=modified_dataset,
        test=replace(
            split.test,
            examples=modified_test,
        ),
    )

    original = manager.train(split).summary()

    modified = manager.train(modified_split).summary()

    assert original == modified
