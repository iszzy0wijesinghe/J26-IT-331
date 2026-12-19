"""Tests for operational C3 evaluation consistency verification."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.live_cross_sensor_snapshot import (
    CROSS_SENSOR_SNAPSHOT_VERSION,
)
from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
)
from components.c3_forecasting.operational_model_compatibility import (
    ModelFeatureReference,
    OperationalModelManifest,
)
from components.c3_forecasting.operational_model_verification import (
    EvaluationPolicy,
    OperationalEvaluationEvidence,
    OperationalEvaluationRow,
    build_registry_verification_report,
    calculate_model_contract_sha256,
    evaluate_operational_evidence,
    load_candidate_evidence,
)
from shared.enums.domain import SourceOrigin

CUTOFF = datetime(
    2026,
    12,
    1,
    tzinfo=UTC,
)

COMPLETED = datetime(
    2026,
    12,
    10,
    tzinfo=UTC,
)


def make_manifest():
    return OperationalModelManifest(
        model_id="MODEL-TEST",
        source_origin=SourceOrigin.PHYSICAL_DEMO,
        zone_id="ZONE-A",
        target_sensor_instance_id="SM-01",
        target_family="soil_moisture",
        target_canonical_unit="fraction",
        target_calibration_version="test-1",
        horizon_seconds=1800,
        registry_sha256="a" * 64,
        readiness_policy_sha256="b" * 64,
        feature_config_sha256="c" * 64,
        cross_sensor_config_sha256="d" * 64,
        training_dataset_sha256="e" * 64,
        evaluation_report_sha256="f" * 64,
        model_artifact_sha256="1" * 64,
        training_data_cutoff=CUTOFF,
        evaluation_completed_at=COMPLETED,
        feature_references=[
            ModelFeatureReference(
                scope="SENSOR",
                sensor_instance_id="SM-01",
                feature_name="latest_value",
                feature_schema_sha256="2" * 64,
            ),
        ],
    )


def make_row(index=0, **overrides):
    origin = CUTOFF + timedelta(
        hours=index + 1,
    )

    target_at = origin + timedelta(
        seconds=1800,
    )

    values = {
        "forecast_origin": origin,
        "target_at": target_at,
        "predicted_value": 0.31,
        "baseline_value": 0.35,
        "actual_value": 0.30,
        "actual_observation_id": f"ACTUAL-{index}",
        "actual_observed_at": target_at,
        "actual_available_at": target_at,
        "actual_eligible": True,
        "actual_is_estimated": False,
    }

    values.update(overrides)

    return OperationalEvaluationRow.model_validate(
        values,
    )


def make_evidence(
    manifest=None,
    rows=None,
):
    if manifest is None:
        manifest = make_manifest()

    if rows is None:
        rows = [make_row(index) for index in range(40)]

    return OperationalEvaluationEvidence(
        model_contract_sha256=(calculate_model_contract_sha256(manifest)),
        evaluation_completed_at=COMPLETED,
        rows=rows,
    )


def evaluate(
    evidence=None,
    manifest=None,
    policy=None,
):
    if manifest is None:
        manifest = make_manifest()

    if evidence is None:
        evidence = make_evidence(manifest)

    return evaluate_operational_evidence(
        manifest=manifest,
        evidence=evidence,
        policy=policy,
    )


def test_default_policy():
    policy = EvaluationPolicy()

    assert policy.minimum_scored_examples == 30
    assert policy.minimum_coverage == 0.90


def test_valid_evaluation_policy_passes():
    result = evaluate()

    assert result["evaluation_policy_passed"]

    assert result["status"] == "EVALUATION_POLICY_PASSED"


def test_mae_recalculated():
    result = evaluate()

    assert result["metrics"]["candidate_mae"] == (pytest.approx(0.01))


def test_rmse_recalculated():
    result = evaluate()

    assert result["metrics"]["candidate_rmse"] == (pytest.approx(0.01))


def test_bias_recalculated():
    result = evaluate()

    assert result["metrics"]["candidate_bias"] == (pytest.approx(0.01))


def test_baseline_improvement():
    result = evaluate()

    assert result["metrics"]["baseline_improvement_percent"] == pytest.approx(80.0)


def test_insufficient_examples():
    evidence = make_evidence(
        rows=[make_row(0)],
    )

    result = evaluate(evidence=evidence)

    assert "INSUFFICIENT_EVALUATION_EXAMPLES" in (result["issues"])


def test_insufficient_coverage():
    rows = [make_row(index) for index in range(20)]

    rows.extend(
        make_row(
            index,
            predicted_value=None,
        )
        for index in range(20, 40)
    )

    result = evaluate(
        evidence=make_evidence(rows=rows),
    )

    assert "INSUFFICIENT_EVALUATION_COVERAGE" in (result["issues"])


def test_estimated_actual_excluded():
    evidence = make_evidence(
        rows=[
            make_row(0),
            make_row(
                1,
                actual_is_estimated=True,
            ),
        ]
    )

    result = evaluate(
        evidence=evidence,
    )

    assert result["metrics"]["estimated_actual_count"] == 1

    assert result["metrics"]["common_scored_examples"] == 1


def test_ineligible_actual_excluded():
    evidence = make_evidence(
        rows=[
            make_row(0),
            make_row(
                1,
                actual_eligible=False,
            ),
        ]
    )

    result = evaluate(
        evidence=evidence,
    )

    assert result["metrics"]["ineligible_actual_count"] == 1

    assert result["metrics"]["common_scored_examples"] == 1


def test_missing_actual_excluded():
    row = make_row(
        actual_value=None,
        actual_observation_id=None,
        actual_observed_at=None,
        actual_available_at=None,
        actual_eligible=False,
    )

    result = evaluate(
        evidence=make_evidence(rows=[row]),
    )

    assert result["metrics"]["missing_actual_count"] == 1

    assert result["metrics"]["common_scored_examples"] == 0


def test_missing_actual_cannot_be_eligible():
    row = make_row(
        actual_value=None,
        actual_eligible=True,
    )

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=[row]),
        )


def test_missing_baseline_excluded():
    row = make_row(
        baseline_value=None,
    )

    result = evaluate(
        evidence=make_evidence(rows=[row]),
    )

    assert result["metrics"]["missing_baseline_count"] == 1

    assert result["metrics"]["common_scored_examples"] == 0


def test_worse_than_baseline():
    rows = [
        make_row(
            index,
            predicted_value=0.40,
        )
        for index in range(40)
    ]

    result = evaluate(
        evidence=make_evidence(rows=rows),
    )

    assert "INSUFFICIENT_BASELINE_IMPROVEMENT" in (result["issues"])


def test_perfect_baseline_not_claimed_as_improvement():
    rows = [
        make_row(
            index,
            baseline_value=0.30,
            predicted_value=0.30,
        )
        for index in range(40)
    ]

    result = evaluate(
        evidence=make_evidence(rows=rows),
    )

    assert "BASELINE_IMPROVEMENT_NOT_ESTABLISHED" in (result["issues"])


def test_maximum_mae_policy():
    result = evaluate(
        policy=EvaluationPolicy(
            maximum_mae=0.001,
        ),
    )

    assert "MAXIMUM_MAE_EXCEEDED" in result["issues"]


def test_duplicate_forecast_origin():
    row = make_row(0)

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=[row, row]),
        )


def test_duplicate_actual_observation():
    rows = [
        make_row(0),
        make_row(
            1,
            actual_observation_id="ACTUAL-0",
        ),
    ]

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=rows),
        )


def test_training_overlap_rejected():
    target = CUTOFF + timedelta(minutes=30)

    row = make_row(
        forecast_origin=CUTOFF,
        target_at=target,
        actual_observed_at=target,
        actual_available_at=target,
    )

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=[row]),
        )


def test_incorrect_target_horizon():
    row = make_row(
        target_at=CUTOFF + timedelta(hours=5),
    )

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=[row]),
        )


def test_incorrect_actual_timestamp():
    row = make_row(
        actual_observed_at=CUTOFF,
    )

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=[row]),
        )


def test_future_actual_availability():
    row = make_row(
        actual_available_at=(COMPLETED + timedelta(days=1)),
    )

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=[row]),
        )


def test_incomplete_actual_provenance():
    row = make_row(
        actual_observation_id=None,
    )

    with pytest.raises(ValueError):
        evaluate(
            evidence=make_evidence(rows=[row]),
        )


def test_model_contract_mismatch():
    evidence = make_evidence().model_copy(
        update={
            "model_contract_sha256": "9" * 64,
        }
    )

    with pytest.raises(ValueError):
        evaluate(evidence=evidence)


def test_contract_avoids_circular_checksum():
    manifest = make_manifest()

    updated = manifest.model_copy(
        update={
            "evaluation_report_sha256": "9" * 64,
        }
    )

    assert calculate_model_contract_sha256(manifest) == (calculate_model_contract_sha256(updated))


def test_changed_model_artifact_changes_contract():
    manifest = make_manifest()

    updated = manifest.model_copy(
        update={
            "model_artifact_sha256": "9" * 64,
        }
    )

    assert calculate_model_contract_sha256(manifest) != (calculate_model_contract_sha256(updated))


def test_evaluation_file_checksum_rejected(tmp_path):
    manifest = make_manifest()

    directory = tmp_path / manifest.model_id

    directory.mkdir()

    (directory / "manifest.json").write_text(
        manifest.model_dump_json(),
        encoding="utf-8",
    )

    (directory / "evaluation_report.json").write_text(
        make_evidence(manifest).model_dump_json(),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="evaluation file checksum",
    ):
        load_candidate_evidence(
            directory=directory,
            root=tmp_path,
            expected_manifest_sha256=canonical_sha256(manifest.model_dump(mode="json")),
        )


def test_empty_registry_report(tmp_path):
    snapshot = {
        "snapshot_version": CROSS_SENSOR_SNAPSHOT_VERSION,
        "source_origin": "PHYSICAL_DEMO",
        "forecast_origin": COMPLETED.isoformat(),
        "generated_feature_row_count": 0,
        "generated_zone_feature_row_count": 0,
        "feature_rows": [],
        "zone_feature_rows": [],
        "predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    snapshot["snapshot_sha256"] = canonical_sha256(
        snapshot,
    )

    result = build_registry_verification_report(
        snapshot=snapshot,
        registry_directory=tmp_path,
    )

    assert result["status"] == "NO_MODEL_CANDIDATES"

    assert result["evaluated_candidate_count"] == 0


def test_evaluation_pass_does_not_authorize_model():
    result = evaluate()

    assert result["evaluation_policy_passed"]
    assert not result["actual_golden_provenance_verified"]
    assert not result["evaluation_evidence_verified"]
    assert not result["forecasting_authorized"]
    assert not result["model_artifact_loaded"]


def test_no_production_approval():
    result = evaluate()

    assert not result["production_approval"]
    assert not result["automatic_warning_authorized"]


def test_deterministic_evaluation():
    first = evaluate()

    second = evaluate()

    assert first == second
