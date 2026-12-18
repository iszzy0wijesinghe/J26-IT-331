"""Tests for the GeoNex C3 forecasting selection engine."""

import pytest
from pydantic import ValidationError

from components.c3_forecasting.forecast_selection import (
    EvaluationEvidence,
    ForecastScope,
    QualificationPolicy,
    calculate_improvement,
    select_forecast_method,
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
        policy_version="1.0.0",
        minimum_examples=100,
        minimum_coverage=0.90,
        maximum_mae=0.02,
        maximum_rmse=0.03,
        minimum_improvement_percent=5.0,
    )


@pytest.fixture
def baseline_validation(scope):
    return EvaluationEvidence(
        scope=scope,
        model_id="persistence-v1",
        method="PERSISTENCE",
        phase="VALIDATION",
        target_set_id="validation-targets-001",
        expected_targets=200,
        scored_targets=200,
        mae=0.01,
        rmse=0.015,
    )


@pytest.fixture
def baseline_test(scope):
    return EvaluationEvidence(
        scope=scope,
        model_id="persistence-v1",
        method="PERSISTENCE",
        phase="INDEPENDENT_TEST",
        target_set_id="test-targets-001",
        expected_targets=200,
        scored_targets=200,
        mae=0.01,
        rmse=0.015,
    )


@pytest.fixture
def ml_validation(scope):
    return EvaluationEvidence(
        scope=scope,
        model_id="residual-rf-v1",
        method="ML",
        phase="VALIDATION",
        target_set_id="validation-targets-001",
        expected_targets=200,
        scored_targets=200,
        mae=0.007,
        rmse=0.012,
    )


@pytest.fixture
def ml_test(scope):
    return EvaluationEvidence(
        scope=scope,
        model_id="residual-rf-v1",
        method="ML",
        phase="INDEPENDENT_TEST",
        target_set_id="test-targets-001",
        expected_targets=200,
        scored_targets=200,
        mae=0.008,
        rmse=0.013,
    )


@pytest.fixture
def evidence(
    scope,
    policy,
    baseline_validation,
    baseline_test,
    ml_validation,
    ml_test,
):
    return {
        "scope": scope,
        "policy": policy,
        "baseline_validation": baseline_validation,
        "baseline_test": baseline_test,
        "ml_validation": ml_validation,
        "ml_test": ml_test,
    }


def test_improvement_calculation():
    assert calculate_improvement(
        0.008,
        0.01,
    ) == pytest.approx(20.0)


def test_negative_improvement():
    assert calculate_improvement(
        0.015,
        0.01,
    ) == pytest.approx(-50.0)


def test_zero_baseline_error():
    assert (
        calculate_improvement(
            0.001,
            0.0,
        )
        is None
    )


def test_qualified_ml_selected(evidence):
    result = select_forecast_method(**evidence)

    assert result.status == "RESEARCH_QUALIFIED"
    assert result.selected_method == "ML"

    assert result.selected_model_id == ("residual-rf-v1")


def test_selected_improvement_preserved(evidence):
    result = select_forecast_method(**evidence)

    assert result.validation_improvement_percent == (pytest.approx(30.0))

    assert result.independent_improvement_percent == (pytest.approx(20.0))


def test_persistence_selected_without_ml(evidence):
    evidence["ml_validation"] = None
    evidence["ml_test"] = None

    result = select_forecast_method(**evidence)

    assert result.status == "RESEARCH_QUALIFIED"
    assert result.selected_method == "PERSISTENCE"


def test_unqualified_ml_uses_persistence(
    evidence,
    ml_validation,
):
    evidence["ml_validation"] = ml_validation.model_copy(update={"mae": 0.012})

    result = select_forecast_method(**evidence)

    assert result.selected_method == "PERSISTENCE"

    assert "validation_insufficient_improvement" in result.ml_rejection_reasons


def test_independent_ml_failure(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(update={"mae": 0.012})

    result = select_forecast_method(**evidence)

    assert result.selected_method == "PERSISTENCE"

    assert "independent_test_insufficient_improvement" in result.ml_rejection_reasons


def test_missing_independent_ml_evaluation(evidence):
    evidence["ml_test"] = None

    result = select_forecast_method(**evidence)

    assert result.selected_method == "PERSISTENCE"

    assert "independent_test_evidence_missing" in result.ml_rejection_reasons


def test_baseline_not_automatically_qualified(evidence):
    evidence["baseline_test"] = None
    evidence["ml_validation"] = None
    evidence["ml_test"] = None

    result = select_forecast_method(**evidence)

    assert result.status == "UNAVAILABLE"
    assert result.selected_method is None


def test_missing_comparison_evidence(evidence):
    evidence["baseline_test"] = None

    result = select_forecast_method(**evidence)

    assert result.status == "UNAVAILABLE"

    assert "qualified_comparison_evidence_unavailable" in result.ml_rejection_reasons


def test_no_evaluation_evidence(scope, policy):
    result = select_forecast_method(
        scope=scope,
        policy=policy,
    )

    assert result.status == "UNAVAILABLE"
    assert result.selected_model_id is None


def test_insufficient_validation_coverage(
    evidence,
    ml_validation,
):
    evidence["ml_validation"] = ml_validation.model_copy(update={"scored_targets": 150})

    result = select_forecast_method(**evidence)

    assert result.selected_method == "PERSISTENCE"

    assert "validation_insufficient_coverage" in result.ml_rejection_reasons


def test_insufficient_independent_examples(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(
        update={
            "scored_targets": 50,
            "expected_targets": 50,
        }
    )

    result = select_forecast_method(**evidence)

    assert "independent_test_insufficient_examples" in result.ml_rejection_reasons


def test_maximum_mae_requirement(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(update={"mae": 0.025})

    result = select_forecast_method(**evidence)

    assert "independent_test_maximum_mae_exceeded" in result.ml_rejection_reasons


def test_maximum_rmse_requirement(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(update={"rmse": 0.04})

    result = select_forecast_method(**evidence)

    assert "independent_test_maximum_rmse_exceeded" in result.ml_rejection_reasons


def test_baseline_accuracy_requirement(
    evidence,
    baseline_test,
):
    evidence["baseline_test"] = baseline_test.model_copy(
        update={
            "mae": 0.05,
            "rmse": 0.06,
        }
    )

    evidence["ml_validation"] = None
    evidence["ml_test"] = None

    result = select_forecast_method(**evidence)

    assert result.status == "UNAVAILABLE"

    assert "independent_test_maximum_mae_exceeded" in result.baseline_rejection_reasons


def test_ml_can_pass_when_baseline_accuracy_fails(
    evidence,
    baseline_test,
):
    evidence["baseline_test"] = baseline_test.model_copy(
        update={
            "mae": 0.05,
            "rmse": 0.06,
        }
    )

    result = select_forecast_method(**evidence)

    assert result.selected_method == "ML"


def test_target_set_mismatch(evidence, ml_test):
    evidence["ml_test"] = ml_test.model_copy(update={"target_set_id": "different-targets"})

    result = select_forecast_method(**evidence)

    assert result.selected_method == "PERSISTENCE"

    assert "independent_test_target_set_mismatch" in result.ml_rejection_reasons


def test_model_identity_mismatch(evidence, ml_test):
    evidence["ml_test"] = ml_test.model_copy(update={"model_id": "another-model"})

    result = select_forecast_method(**evidence)

    assert "evaluation_model_identity_mismatch" in result.ml_rejection_reasons


def test_reused_evaluation_targets(
    evidence,
    ml_test,
    ml_validation,
):
    evidence["ml_test"] = ml_test.model_copy(
        update={
            "target_set_id": (ml_validation.target_set_id),
        }
    )

    result = select_forecast_method(**evidence)

    assert "evaluation_target_set_reused" in result.ml_rejection_reasons


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("zone_id", "ZONE-B"),
        ("sensor_instance_id", "SM-B1"),
        ("family", "temperature"),
        ("unit", "percent"),
        ("horizon_seconds", 7200),
        ("dataset_id", "different-dataset"),
        ("split_id", "different-split"),
    ],
)
def test_forecasting_scope_separation(
    evidence,
    scope,
    ml_test,
    field,
    value,
):
    wrong_scope = scope.model_copy(update={field: value})

    evidence["ml_test"] = ml_test.model_copy(update={"scope": wrong_scope})

    result = select_forecast_method(**evidence)

    assert result.selected_method == "PERSISTENCE"

    assert "independent_test_scope_mismatch" in result.ml_rejection_reasons


def test_wrong_evaluation_phase(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(update={"phase": "VALIDATION"})

    result = select_forecast_method(**evidence)

    assert "independent_test_phase_mismatch" in result.ml_rejection_reasons


def test_wrong_forecasting_method(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(update={"method": "PERSISTENCE"})

    result = select_forecast_method(**evidence)

    assert "independent_test_method_mismatch" in result.ml_rejection_reasons


def test_expected_target_count_mismatch(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(update={"expected_targets": 210})

    result = select_forecast_method(**evidence)

    assert "independent_test_expected_target_count_mismatch" in result.ml_rejection_reasons


def test_scored_target_count_mismatch(
    evidence,
    ml_test,
):
    evidence["ml_test"] = ml_test.model_copy(update={"scored_targets": 195})

    result = select_forecast_method(**evidence)

    assert "independent_test_scored_target_count_mismatch" in result.ml_rejection_reasons


def test_invalid_evaluation_counts(baseline_test):
    data = baseline_test.model_dump()

    data["scored_targets"] = 300

    with pytest.raises(ValidationError):
        EvaluationEvidence.model_validate(data)


@pytest.mark.parametrize(
    "invalid_value",
    [
        -1.0,
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_invalid_mae(
    baseline_test,
    invalid_value,
):
    data = baseline_test.model_dump()

    data["mae"] = invalid_value

    with pytest.raises(ValidationError):
        EvaluationEvidence.model_validate(data)


def test_coverage_calculation(baseline_test):
    data = baseline_test.model_dump()

    data["scored_targets"] = 180

    record = EvaluationEvidence.model_validate(data)

    assert record.coverage == pytest.approx(0.9)


def test_invalid_policy():
    with pytest.raises(ValidationError):
        QualificationPolicy(
            policy_version="1.0.0",
            minimum_examples=100,
            minimum_coverage=1.5,
            maximum_mae=0.02,
            maximum_rmse=0.03,
            minimum_improvement_percent=5.0,
        )


def test_no_automatic_production_approval(evidence):
    result = select_forecast_method(**evidence)

    assert result.production_approval is False


def test_decision_serialization(evidence):
    result = select_forecast_method(**evidence)

    serialized = result.model_dump()

    assert serialized["selected_method"] == "ML"

    assert serialized["scope"]["horizon_seconds"] == (3600)

    assert serialized["policy_version"] == "1.0.0"
