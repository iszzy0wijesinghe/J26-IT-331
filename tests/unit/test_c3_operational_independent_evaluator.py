"""Tests for operational independent candidate evaluation."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from components.c3_forecasting import (
    operational_independent_evaluator as evaluator,
)
from components.c3_forecasting import (
    operational_ml_adapter as adapter,
)
from components.c3_forecasting import (
    operational_ml_training as training,
)
from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
)


@pytest.fixture
def policy():
    return {
        "minimum_test_examples": 30,
        "minimum_test_coverage": 0.9,
        "minimum_baseline_improvement_percent": 1.0,
    }


@pytest.fixture
def actual():
    return np.linspace(
        0.2,
        0.7,
        30,
        dtype=np.float64,
    )


@pytest.fixture
def operational_files(monkeypatch):
    origin = datetime(
        2025,
        1,
        1,
        tzinfo=UTC,
    )

    examples = []

    snapshots = []

    assignments = []

    summary = {
        "source_origin": "SYNTHETIC",
        "zone_id": "ZONE-A",
        "sensor_instance_id": "SM-01",
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "calibration_version": "1.0.0",
        "horizon_seconds": 1800,
        "planned_training_examples": 100,
        "planned_validation_examples": 20,
        "planned_test_examples": 30,
        "minimum_split_counts_satisfied": True,
    }

    for index in range(150):
        forecast_origin = origin + timedelta(hours=index * 2)

        target = forecast_origin + timedelta(minutes=30)

        actual_value = 0.20 + (index % 10) * 0.05

        snapshot_id = f"snapshot-{index}"

        example_id = f"example-{index}"

        example = {
            "example_id": example_id,
            "source_origin": "SYNTHETIC",
            "zone_id": "ZONE-A",
            "sensor_instance_id": "SM-01",
            "family": "soil_moisture",
            "canonical_unit": "fraction",
            "calibration_version": "1.0.0",
            "forecast_origin": (forecast_origin.isoformat()),
            "target_at": target.isoformat(),
            "horizon_seconds": 1800,
            "feature_snapshot_sha256": snapshot_id,
            "example_available": True,
            "actual_value": actual_value,
            "baseline_value": actual_value - 0.1,
            "actual_eligible": True,
            "actual_is_estimated": False,
            "actual_observation_id": f"actual-{index}",
            "actual_event_id": f"event-{index}",
            "actual_observed_at": target.isoformat(),
            "actual_available_at": target.isoformat(),
            "actual_stored_at": target.isoformat(),
        }

        snapshot = {
            "snapshot_sha256": snapshot_id,
            "source_origin": "SYNTHETIC",
            "forecast_origin": (forecast_origin.isoformat()),
            "registry_sha256": "1" * 64,
            "readiness_policy_sha256": "2" * 64,
            "feature_config_sha256": "3" * 64,
            "cross_sensor_config_sha256": "4" * 64,
            "feature_rows": [
                {
                    "source_origin": "SYNTHETIC",
                    "forecast_origin": (forecast_origin.isoformat()),
                    "zone_id": "ZONE-A",
                    "sensor_instance_id": "SM-01",
                    "family": "soil_moisture",
                    "canonical_unit": "fraction",
                    "calibration_version": "1.0.0",
                    "feature_schema_sha256": ("a" * 64),
                    "features": {
                        "latest_value": (actual_value - 0.1),
                    },
                }
            ],
            "zone_feature_rows": [],
        }

        if index < 100:
            partition = "TRAINING"

        elif index < 120:
            partition = "VALIDATION"

        else:
            partition = "TEST"

        assignment = {
            "example_id": example_id,
            "source_origin": "SYNTHETIC",
            "zone_id": "ZONE-A",
            "sensor_instance_id": "SM-01",
            "horizon_seconds": 1800,
            "forecast_origin": (forecast_origin.isoformat()),
            "target_at": target.isoformat(),
            "planned_partition": partition,
            "partition": partition,
            "reason": None,
        }

        examples.append(example)

        snapshots.append(snapshot)

        assignments.append(assignment)

    dataset = {
        "source_origin": "SYNTHETIC",
        "dataset_sha256": "b" * 64,
        "examples": examples,
        "feature_snapshots": snapshots,
    }

    split = {
        "configuration": {},
        "split_sha256": "c" * 64,
        "groups": [summary],
        "assignments": assignments,
    }

    # The production splitter is separately tested.
    # This fixture isolates end-to-end model evaluation.

    monkeypatch.setattr(
        adapter,
        "build_operational_dataset_split",
        lambda **kwargs: deepcopy(split),
    )

    return dataset, split


@pytest.fixture
def candidate_run(
    operational_files,
    tmp_path,
):
    dataset, split = operational_files

    inputs = adapter.build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    config = EnvironmentalMLConfig(
        candidate_models=("ridge",),
        ridge_alpha=0.01,
        minimum_training_examples=100,
        minimum_validation_examples=20,
    )

    report = training.run_operational_training(
        inputs=inputs,
        config=config,
        output_root=tmp_path,
        acknowledge_development_training=True,
    )

    assert report["selected_candidate_count"] == 1

    report_path = tmp_path / report["run_id"] / "training_report.json"

    return dataset, split, report, report_path


def execute_evaluation(candidate_run):
    dataset, split, _, path = candidate_run

    return evaluator.run_independent_evaluation(
        dataset=dataset,
        split=split,
        training_report_path=path,
        trust_local_candidates=True,
    )


def test_checksum_verification():
    document = {
        "version": 1,
    }

    document["checksum"] = training.canonical_sha256(document)

    evaluator.verify_document_checksum(
        document,
        "checksum",
    )


def test_checksum_tampering():
    document = {
        "version": 1,
        "checksum": "invalid",
    }

    with pytest.raises(
        ValueError,
        match="checksum",
    ):
        evaluator.verify_document_checksum(
            document,
            "checksum",
        )


def test_perfect_test_predictions(
    actual,
    policy,
):
    result = evaluator.evaluate_test_metrics(
        actual=actual,
        predictions=actual.copy(),
        persistence=actual - 0.1,
        training_median=0.45,
        planned_examples=30,
        policy=policy,
    )

    assert result["evaluation_policy_passed"] is True

    assert result["candidate_metrics"]["mae"] == 0.0

    assert result["test_coverage"] == 1.0


def test_poor_test_predictions(
    actual,
    policy,
):
    result = evaluator.evaluate_test_metrics(
        actual=actual,
        predictions=actual + 1.0,
        persistence=actual - 0.1,
        training_median=0.45,
        planned_examples=30,
        policy=policy,
    )

    assert result["evaluation_policy_passed"] is False


def test_missing_targets_affect_coverage(
    actual,
    policy,
):
    result = evaluator.evaluate_test_metrics(
        actual=actual,
        predictions=actual.copy(),
        persistence=actual - 0.1,
        training_median=0.45,
        planned_examples=100,
        policy=policy,
    )

    assert result["test_coverage"] == 0.3

    assert "INSUFFICIENT_TEST_COVERAGE" in result["rejection_reasons"]


def test_perfect_baseline_rejected(
    actual,
    policy,
):
    result = evaluator.evaluate_test_metrics(
        actual=actual,
        predictions=actual.copy(),
        persistence=actual.copy(),
        training_median=0.45,
        planned_examples=30,
        policy=policy,
    )

    assert result["evaluation_policy_passed"] is False

    assert "PERFECT_BASELINE_CANNOT_BE_IMPROVED" in result["rejection_reasons"]


def test_insufficient_test_examples(
    actual,
    policy,
):
    result = evaluator.evaluate_test_metrics(
        actual=actual[:10],
        predictions=actual[:10].copy(),
        persistence=actual[:10] - 0.1,
        training_median=0.45,
        planned_examples=10,
        policy=policy,
    )

    assert "INSUFFICIENT_TEST_EXAMPLES" in result["rejection_reasons"]


def test_path_traversal_rejected(
    tmp_path,
):
    artifact = {
        "model_id": "../outside",
        "candidate_directory": "../outside",
    }

    with pytest.raises(ValueError):
        evaluator.resolve_candidate_directory(
            tmp_path,
            artifact,
        )


def test_unexpected_candidate_filename(
    tmp_path,
):
    with pytest.raises(ValueError):
        evaluator.read_candidate_file(
            tmp_path,
            "../outside.txt",
        )


def test_test_partition_requires_permission(
    operational_files,
):
    dataset, split = operational_files

    inputs = adapter.build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    group = inputs.groups[0]

    with pytest.raises(
        ValueError,
        match="not authorized",
    ):
        adapter.make_partition(
            group=group.group,
            examples=[],
            snapshots={},
            references=group.feature_references,
            expected_configuration=(group.configuration_hashes),
            partition="TEST",
        )


def test_end_to_end_independent_evaluation(
    candidate_run,
):
    report = execute_evaluation(candidate_run)

    assert report["candidate_count"] == 1

    assert report["evaluated_candidate_count"] == 1

    assert report["test_policy_passed_count"] == 1

    assert report["passed_horizons_seconds"] == [1800]

    result = report["results"][0]

    assert result["status"] == ("INDEPENDENT_TEST_POLICY_PASSED")

    assert len(result["predictions"]) == 30

    assert result["metrics"]["test_coverage"] == 1.0


def test_test_predictions_use_unseen_examples(
    candidate_run,
):
    report = execute_evaluation(candidate_run)

    predictions = report["results"][0]["predictions"]

    assert predictions[0]["example_id"] == ("example-120")

    assert predictions[-1]["example_id"] == ("example-149")


def test_explicit_artifact_trust_required(
    candidate_run,
):
    dataset, split, _, path = candidate_run

    with pytest.raises(
        ValueError,
        match="trust",
    ):
        evaluator.run_independent_evaluation(
            dataset=dataset,
            split=split,
            training_report_path=path,
        )


def test_modified_artifact_rejected(
    candidate_run,
):
    _, _, training_report, path = candidate_run

    artifact = training_report["artifacts"][0]

    model_path = path.parent / artifact["model_id"] / "model.joblib"

    with model_path.open("ab") as handle:
        handle.write(b"modified")

    result = execute_evaluation(candidate_run)

    assert result["test_policy_passed_count"] == 0

    assert result["results"][0]["status"] == ("EVALUATION_FAILED")


def test_no_automatic_retraining(
    candidate_run,
):
    report = execute_evaluation(candidate_run)

    assert report["models_retrained"] is False


def test_no_automatic_deployment(
    candidate_run,
):
    report = execute_evaluation(candidate_run)

    assert report["operational_models_registered"] is False

    assert report["forecasting_authorized"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False


def test_report_integrity(
    candidate_run,
):
    report = execute_evaluation(candidate_run)

    evaluator.verify_document_checksum(
        report,
        "evaluation_report_sha256",
    )


def test_training_dataset_mismatch(
    candidate_run,
):
    dataset, split, _, path = candidate_run

    modified = {
        **dataset,
        "dataset_sha256": "d" * 64,
    }

    with pytest.raises(
        ValueError,
        match="Training dataset checksum mismatch",
    ):
        evaluator.run_independent_evaluation(
            dataset=modified,
            split=split,
            training_report_path=path,
            trust_local_candidates=True,
        )


def test_empty_selected_candidates(
    operational_files,
    tmp_path,
):
    dataset, split = operational_files

    inputs = adapter.build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    group = inputs.groups[0]

    empty = replace(
        group,
        planned_validation_examples=100,
    )

    modified_inputs = replace(
        inputs,
        groups=(empty,),
    )

    config = EnvironmentalMLConfig(
        candidate_models=("ridge",),
    )

    report = training.run_operational_training(
        inputs=modified_inputs,
        config=config,
        output_root=tmp_path,
        acknowledge_development_training=True,
    )

    assert report["selected_candidate_count"] == 0

    path = tmp_path / report["run_id"] / "training_report.json"

    result = evaluator.run_independent_evaluation(
        dataset=dataset,
        split=split,
        training_report_path=path,
    )

    assert result["status"] == ("NO_SELECTED_CANDIDATES")

    assert result["candidate_count"] == 0

    assert result["independent_test_completed"] is False
