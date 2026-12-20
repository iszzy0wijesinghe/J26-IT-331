"""Tests for operational GeoNex candidate registration."""

import json
from dataclasses import replace

import joblib
import pytest
from test_c3_operational_independent_evaluator import (
    candidate_run,  # noqa: F401
    operational_files,  # noqa: F401
)

from components.c3_forecasting import (
    operational_independent_evaluator as evaluator,
)
from components.c3_forecasting import (
    operational_ml_adapter as adapter,
)
from components.c3_forecasting import (
    operational_ml_training as training,
)
from components.c3_forecasting import (
    operational_model_registration as registration,
)
from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
)
from components.c3_forecasting.operational_model_registry import (
    discover_manifests,
)
from components.c3_forecasting.operational_model_verification import (
    load_candidate_evidence,
)


@pytest.fixture
def evaluated_candidate(candidate_run):  # noqa: F811
    dataset, split, training_report, path = candidate_run

    evaluation = evaluator.run_independent_evaluation(
        dataset=dataset,
        split=split,
        training_report_path=path,
        trust_local_candidates=True,
    )

    assert evaluation["test_policy_passed_count"] == 1

    evaluation_path = path.parent / "independent_evaluation.json"

    training.write_json(
        evaluation_path,
        evaluation,
    )

    return (
        dataset,
        split,
        training_report,
        path,
        evaluation,
        evaluation_path,
    )


def execute_registration(
    evaluated_candidate,
    registry,
    *,
    acknowledge=True,
):
    (
        dataset,
        split,
        _,
        training_path,
        _,
        evaluation_path,
    ) = evaluated_candidate

    return registration.register_operational_candidates(
        dataset=dataset,
        split=split,
        training_report_path=training_path,
        evaluation_report_path=evaluation_path,
        registry_directory=registry,
        acknowledge_local_registration=acknowledge,
    )


def test_registration_acknowledgement_required(
    evaluated_candidate,
    tmp_path,
):
    with pytest.raises(
        ValueError,
        match="acknowledgement",
    ):
        execute_registration(
            evaluated_candidate,
            tmp_path / "registry",
            acknowledge=False,
        )


def test_register_evaluated_candidate(
    evaluated_candidate,
    tmp_path,
):
    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["registered_candidate_count"] == 1

    assert report["rejected_candidate_count"] == 0

    assert report["status"] == ("OPERATIONAL_CANDIDATES_REGISTERED")


def test_registered_candidate_files(
    evaluated_candidate,
    tmp_path,
):
    registry = tmp_path / "registry"

    report = execute_registration(
        evaluated_candidate,
        registry,
    )

    item = report["registered_candidates"][0]

    directory = registry / item["model_id"]

    assert (directory / "model.joblib").is_file()

    assert (directory / "manifest.json").is_file()

    assert (directory / "evaluation_report.json").is_file()

    assert (directory / "candidate_metadata.json").is_file()

    assert (directory / "registration_receipt.json").is_file()


def test_existing_registry_discovery(
    evaluated_candidate,
    tmp_path,
):
    registry = tmp_path / "registry"

    execute_registration(
        evaluated_candidate,
        registry,
    )

    manifests, rejected = discover_manifests(registry)

    assert len(manifests) == 1

    assert rejected == []

    _, manifest = manifests[0]

    assert manifest.horizon_seconds == 1800


def test_existing_evidence_loader(
    evaluated_candidate,
    tmp_path,
):
    registry = tmp_path / "registry"

    report = execute_registration(
        evaluated_candidate,
        registry,
    )

    item = report["registered_candidates"][0]

    directory = registry / item["model_id"]

    manifest, evidence = load_candidate_evidence(
        directory=directory.resolve(),
        root=registry.resolve(),
        expected_manifest_sha256=(item["manifest_sha256"]),
    )

    assert manifest.model_id == item["model_id"]

    assert len(evidence.rows) == 30

    assert evidence.evaluation_partition == ("INDEPENDENT_TEST")

    assert training.file_sha256(directory / "manifest.json") == item["manifest_file_sha256"]

    assert (
        registration.registry_canonical_sha256(manifest.model_dump(mode="json"))
        == item["manifest_sha256"]
    )


def test_registered_artifact_checksum(
    evaluated_candidate,
    tmp_path,
):
    registry = tmp_path / "registry"

    report = execute_registration(
        evaluated_candidate,
        registry,
    )

    item = report["registered_candidates"][0]

    directory = registry / item["model_id"]

    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))

    assert training.file_sha256(directory / "model.joblib") == manifest["model_artifact_sha256"]

    assert (
        training.file_sha256(directory / "evaluation_report.json")
        == manifest["evaluation_report_sha256"]
    )


def test_model_algorithm_preserved(
    evaluated_candidate,
    tmp_path,
):
    registry = tmp_path / "registry"

    report = execute_registration(
        evaluated_candidate,
        registry,
    )

    item = report["registered_candidates"][0]

    receipt = json.loads(
        (registry / item["model_id"] / "registration_receipt.json").read_text(encoding="utf-8")
    )

    assert receipt["model_name"] == "ridge"

    evaluator.verify_document_checksum(
        receipt,
        "registration_receipt_sha256",
    )


def test_source_origin_preserved(
    evaluated_candidate,
    tmp_path,
):
    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["source_origin"] == "SYNTHETIC"

    assert report["registered_candidates"][0]["source_origin"] == "SYNTHETIC"


def test_horizon_preserved(
    evaluated_candidate,
    tmp_path,
):
    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["registered_horizons_seconds"] == [1800]


def test_duplicate_registration_rejected(
    evaluated_candidate,
    tmp_path,
):
    registry = tmp_path / "registry"

    first = execute_registration(
        evaluated_candidate,
        registry,
    )

    second = execute_registration(
        evaluated_candidate,
        registry,
    )

    assert first["registered_candidate_count"] == 1

    assert second["registered_candidate_count"] == 0

    assert second["rejected_candidate_count"] == 1

    assert "already registered" in second["rejected_candidates"][0]["issue"]


def test_no_model_deserialization(
    evaluated_candidate,
    tmp_path,
    monkeypatch,
):
    def reject_loading(*args, **kwargs):
        pytest.fail("Registration must not deserialize models")

    monkeypatch.setattr(
        joblib,
        "load",
        reject_loading,
    )

    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["registered_candidate_count"] == 1

    assert report["model_artifacts_loaded"] is False


def test_modified_evaluation_checksum_rejected(
    evaluated_candidate,
    tmp_path,
):
    (
        _,
        _,
        _,
        _,
        evaluation,
        evaluation_path,
    ) = evaluated_candidate

    evaluation["source_origin"] = "PHYSICAL_DEMO"

    evaluation_path.write_text(
        json.dumps(evaluation),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="checksum",
    ):
        execute_registration(
            evaluated_candidate,
            tmp_path / "registry",
        )


def test_modified_actual_rejected(
    evaluated_candidate,
    tmp_path,
):
    (
        _,
        _,
        _,
        _,
        evaluation,
        evaluation_path,
    ) = evaluated_candidate

    evaluation["results"][0]["predictions"][0]["actual_value"] = 0.99

    evaluation.pop("evaluation_report_sha256")

    evaluation["evaluation_report_sha256"] = training.canonical_sha256(evaluation)

    evaluation_path.write_text(
        json.dumps(evaluation),
        encoding="utf-8",
    )

    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["registered_candidate_count"] == 0

    assert report["rejected_candidate_count"] == 1

    assert "actual evidence mismatch" in report["rejected_candidates"][0]["issue"]


def test_missing_prediction_rejected(
    evaluated_candidate,
    tmp_path,
):
    (
        _,
        _,
        _,
        _,
        evaluation,
        evaluation_path,
    ) = evaluated_candidate

    evaluation["results"][0]["predictions"].pop()

    evaluation.pop("evaluation_report_sha256")

    evaluation["evaluation_report_sha256"] = training.canonical_sha256(evaluation)

    evaluation_path.write_text(
        json.dumps(evaluation),
        encoding="utf-8",
    )

    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["registered_candidate_count"] == 0

    assert "prediction completeness mismatch" in report["rejected_candidates"][0]["issue"]


def test_modified_model_rejected(
    evaluated_candidate,
    tmp_path,
):
    (
        _,
        _,
        training_report,
        training_path,
        _,
        _,
    ) = evaluated_candidate

    model_id = training_report["artifacts"][0]["model_id"]

    path = training_path.parent / model_id / "model.joblib"

    with path.open("ab") as handle:
        handle.write(b"modified")

    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["registered_candidate_count"] == 0

    assert report["rejected_candidate_count"] == 1


def test_no_production_approval(
    evaluated_candidate,
    tmp_path,
):
    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    assert report["models_retrained"] is False

    assert report["forecasting_authorized"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False


def test_registration_report_integrity(
    evaluated_candidate,
    tmp_path,
):
    report = execute_registration(
        evaluated_candidate,
        tmp_path / "registry",
    )

    evaluator.verify_document_checksum(
        report,
        "registration_report_sha256",
    )


def test_no_selected_candidates(
    operational_files,  # noqa: F811
    tmp_path,
):
    dataset, split = operational_files

    inputs = adapter.build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    group = replace(
        inputs.groups[0],
        planned_validation_examples=100,
    )

    inputs = replace(
        inputs,
        groups=(group,),
    )

    config = EnvironmentalMLConfig(
        candidate_models=("ridge",),
    )

    training_report = training.run_operational_training(
        inputs=inputs,
        config=config,
        output_root=tmp_path / "candidates",
        acknowledge_development_training=True,
    )

    training_path = tmp_path / "candidates" / training_report["run_id"] / "training_report.json"

    evaluation = evaluator.run_independent_evaluation(
        dataset=dataset,
        split=split,
        training_report_path=training_path,
    )

    evaluation_path = training_path.parent / "independent_evaluation.json"

    training.write_json(
        evaluation_path,
        evaluation,
    )

    report = registration.register_operational_candidates(
        dataset=dataset,
        split=split,
        training_report_path=training_path,
        evaluation_report_path=evaluation_path,
        registry_directory=tmp_path / "registry",
    )

    assert report["status"] == ("NO_TEST_POLICY_PASSED_CANDIDATES")

    assert report["registered_candidate_count"] == 0
