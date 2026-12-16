
"""Tests for C3 independent evaluation and model artifacts."""

from dataclasses import replace

import pytest

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.dataset_splitter import (
    ChronologicalDatasetSplitter,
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
from components.c3_forecasting.ml_test_evaluator import (
    MLIndependentTestEvaluator,
)
from components.c3_forecasting.ml_training_manager import (
    MLTrainingManager,
)
from components.c3_forecasting.model_artifacts import (
    ModelArtifactStore,
    ModelCompatibilityError,
    ModelIntegrityError,
    runtime_versions,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)


@pytest.fixture(scope="module")
def registry():

    return SensorRegistry()


@pytest.fixture(scope="module")
def split():

    dataset = generate_demo_dataset(
        number_of_origins=240,
        random_seed=42,
    )

    return (
        ChronologicalDatasetSplitter()
        .split(dataset)
    )


@pytest.fixture(scope="module")
def forecaster(registry):

    data = load_ml_config().model_dump()

    data["enabled_models"] = [
        "ridge"
    ]

    data["minimum_training_examples"] = 10

    data["minimum_training_origins"] = 10

    data["minimum_validation_examples"] = 5

    data["minimum_validation_origins"] = 5

    return MLForecaster(
        registry=registry,
        config=MLConfig.model_validate(data),
    )


@pytest.fixture(scope="module")
def baseline(registry):

    return BaselineForecaster(
        registry=registry
    )


@pytest.fixture(scope="module")
def training_result(
    forecaster,
    baseline,
    split,
):

    return MLTrainingManager(
        forecaster=forecaster,
        baseline=baseline,
    ).train(split)


@pytest.fixture(scope="module")
def model(
    training_result,
):

    selected = (
        training_result.groups[0]
        .selected_candidate
    )

    assert selected is not None

    return selected.model


@pytest.fixture(scope="module")
def evaluator(
    forecaster,
    baseline,
):

    return MLIndependentTestEvaluator(
        forecaster=forecaster,
        baseline=baseline,
        minimum_test_examples=10,
        minimum_test_origins=10,
    )


@pytest.fixture
def saved_artifact(
    tmp_path,
    model,
):

    store = ModelArtifactStore(
        tmp_path / "models"
    )

    reference = store.save(
        model,
        experiment_id="TEST-001",
        data_purpose="DEVELOPMENT_TEST",
        validation_summary={},
        test_summary={},
    )

    return store, reference


def test_evaluates_selected_candidate(
    evaluator,
    training_result,
    split,
):

    result = evaluator.evaluate(
        training_result,
        split,
    )

    assert result.evaluated_models == 1

    assert (
        result.evaluations[0].model_name
        == "ridge"
    )


def test_independent_test_count(
    evaluator,
    training_result,
    split,
):

    result = evaluator.evaluate(
        training_result,
        split,
    )

    assert (
        result.evaluations[0]
        .metrics.total_examples
        == len(split.test.examples)
    )


def test_test_coverage(
    evaluator,
    training_result,
    split,
):

    result = evaluator.evaluate(
        training_result,
        split,
    )

    assert (
        result.evaluations[0]
        .metrics.coverage
        == 1.0
    )


def test_test_gate_passes(
    evaluator,
    training_result,
    split,
):

    result = evaluator.evaluate(
        training_result,
        split,
    )

    assert result.passed_models == 1


def test_test_does_not_approve_production(
    evaluator,
    training_result,
    split,
):

    result = evaluator.evaluate(
        training_result,
        split,
    )

    assert (
        result.summary()["production_approval"]
        is False
    )

    assert (
        result.evaluations[0]
        .production_approval
        is False
    )


def test_insufficient_test_data(
    forecaster,
    baseline,
    training_result,
    split,
):

    evaluator = MLIndependentTestEvaluator(
        forecaster,
        baseline,
        minimum_test_examples=1000,
    )

    result = evaluator.evaluate(
        training_result,
        split,
    )

    assert result.passed_models == 0

    assert (
        "insufficient_test_examples"
        in result.evaluations[0]
        .rejection_reasons
    )


def test_empty_test_partition(
    evaluator,
    training_result,
    split,
):

    modified = replace(
        split,
        test=replace(
            split.test,
            examples=(),
        ),
    )

    result = evaluator.evaluate(
        training_result,
        modified,
    )

    assert result.passed_models == 0

    assert (
        result.evaluations[0].metrics.mae
        is None
    )


def test_test_boundary_violation(
    evaluator,
    training_result,
    split,
):

    modified = replace(
        split,
        test=replace(
            split.test,
            examples=(
                split.train.examples[0],
            ),
        ),
    )

    with pytest.raises(ValueError):

        evaluator.evaluate(
            training_result,
            modified,
        )


def test_no_selected_candidate(
    evaluator,
    training_result,
    split,
):

    groups = tuple(
        replace(
            group,
            selected_candidate=None,
        )
        for group in training_result.groups
    )

    modified = replace(
        training_result,
        groups=groups,
    )

    result = evaluator.evaluate(
        modified,
        split,
    )

    assert result.evaluated_models == 0


def test_model_files_created(
    saved_artifact,
):

    _, reference = saved_artifact

    assert reference.model_path.is_file()

    assert reference.manifest_path.is_file()

    assert len(reference.model_sha256) == 64

    assert len(
        reference.manifest_sha256
    ) == 64


def test_verify_artifact(
    saved_artifact,
):

    store, reference = saved_artifact

    metadata = store.verify(
        reference.artifact_id,
        expected_manifest_sha256=(
            reference.manifest_sha256
        ),
    )

    assert metadata["model_name"] == "ridge"

    assert metadata["production_approval"] is False


def test_artifact_metadata(
    saved_artifact,
    model,
):

    store, reference = saved_artifact

    metadata = store.verify(
        reference.artifact_id,
        expected_manifest_sha256=(
            reference.manifest_sha256
        ),
    )

    assert metadata["feature_columns"] == list(
        model.feature_columns
    )

    assert (
        metadata["training_examples"]
        == model.training_examples
    )


def test_dependency_versions_preserved(
    saved_artifact,
):

    store, reference = saved_artifact

    metadata = store.verify(
        reference.artifact_id,
        expected_manifest_sha256=(
            reference.manifest_sha256
        ),
    )

    assert (
        metadata["runtime_versions"]
        == runtime_versions()
    )


def test_trusted_model_loading(
    saved_artifact,
    registry,
):

    store, reference = saved_artifact

    loaded = store.load(
        reference.artifact_id,
        expected_manifest_sha256=(
            reference.manifest_sha256
        ),
        registry=registry,
        trusted_source=True,
    )

    assert loaded.model_name == "ridge"


def test_untrusted_loading_rejected(
    saved_artifact,
    registry,
):

    store, reference = saved_artifact

    with pytest.raises(PermissionError):

        store.load(
            reference.artifact_id,
            expected_manifest_sha256=(
                reference.manifest_sha256
            ),
            registry=registry,
        )


def test_prediction_preserved_after_loading(
    saved_artifact,
    registry,
    model,
    forecaster,
    split,
):

    store, reference = saved_artifact

    loaded = store.load(
        reference.artifact_id,
        expected_manifest_sha256=(
            reference.manifest_sha256
        ),
        registry=registry,
        trusted_source=True,
    )

    example = split.test.examples[0]

    original = forecaster.predict(
        model,
        features=example.features,
        group=model.group,
    )

    restored = forecaster.predict(
        loaded,
        features=example.features,
        group=loaded.group,
    )

    assert original == restored


def test_model_tampering_detected(
    saved_artifact,
):

    store, reference = saved_artifact

    with reference.model_path.open("ab") as file:

        file.write(b"tampered")

    with pytest.raises(ModelIntegrityError):

        store.verify(
            reference.artifact_id,
            expected_manifest_sha256=(
                reference.manifest_sha256
            ),
        )


def test_manifest_tampering_detected(
    saved_artifact,
):

    store, reference = saved_artifact

    with reference.manifest_path.open(
        "a",
        encoding="utf-8",
    ) as file:

        file.write("\n")

    with pytest.raises(ModelIntegrityError):

        store.verify(
            reference.artifact_id,
            expected_manifest_sha256=(
                reference.manifest_sha256
            ),
        )


def test_incorrect_manifest_hash(
    saved_artifact,
):

    store, reference = saved_artifact

    with pytest.raises(ModelIntegrityError):

        store.verify(
            reference.artifact_id,
            expected_manifest_sha256="0" * 64,
        )


def test_invalid_artifact_identity(
    saved_artifact,
):

    store, reference = saved_artifact

    with pytest.raises(ModelIntegrityError):

        store.verify(
            "../invalid-path",
            expected_manifest_sha256=(
                reference.manifest_sha256
            ),
        )


def test_registry_version_mismatch(
    saved_artifact,
):

    store, reference = saved_artifact

    data = load_sensor_registry().model_dump()

    data["registry_version"] = "2.0.0"

    registry = SensorRegistry(
        SensorRegistryConfig.model_validate(data)
    )

    with pytest.raises(ModelCompatibilityError):

        store.load(
            reference.artifact_id,
            expected_manifest_sha256=(
                reference.manifest_sha256
            ),
            registry=registry,
            trusted_source=True,
        )


def test_incomplete_artifact_rejected(
    saved_artifact,
):

    store, reference = saved_artifact

    reference.model_path.unlink()

    with pytest.raises(ModelIntegrityError):

        store.verify(
            reference.artifact_id,
            expected_manifest_sha256=(
                reference.manifest_sha256
            ),
        )


def test_distinct_artifact_versions(
    saved_artifact,
    model,
):

    store, first = saved_artifact

    second = store.save(
        model,
        experiment_id="TEST-002",
        data_purpose="DEVELOPMENT_TEST",
        validation_summary={},
        test_summary={},
    )

    assert (
        first.artifact_id
        != second.artifact_id
    )

    assert first.model_path.is_file()

    assert second.model_path.is_file()


def test_invalid_data_purpose(
    tmp_path,
    model,
):

    store = ModelArtifactStore(
        tmp_path / "models"
    )

    with pytest.raises(ValueError):

        store.save(
            model,
            experiment_id="TEST",
            data_purpose="INVALID",
            validation_summary={},
            test_summary={},
        )
