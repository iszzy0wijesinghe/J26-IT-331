"""Evidence-based forecasting method selection for GeoNex C3."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ForecastMethod = Literal["PERSISTENCE", "ML"]

EvaluationPhase = Literal["VALIDATION", "INDEPENDENT_TEST"]

SelectionStatus = Literal[
    "RESEARCH_QUALIFIED",
    "UNAVAILABLE",
]


class SelectionModel(BaseModel):
    """Base configuration for immutable selection records."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        str_strip_whitespace=True,
        allow_inf_nan=False,
    )


class ForecastScope(SelectionModel):
    """Exact forecasting group and dataset context."""

    dataset_id: str = Field(min_length=1)
    split_id: str = Field(min_length=1)

    zone_id: str = Field(min_length=1)
    sensor_instance_id: str = Field(min_length=1)

    family: str = Field(min_length=1)
    unit: str = Field(min_length=1)

    horizon_seconds: int = Field(gt=0)


class QualificationPolicy(SelectionModel):
    """Accuracy requirements supplied per forecasting scope."""

    policy_version: str = Field(min_length=1)

    minimum_examples: int = Field(gt=0)

    minimum_coverage: float = Field(
        gt=0,
        le=1,
    )

    maximum_mae: float = Field(gt=0)

    maximum_rmse: float = Field(gt=0)

    minimum_improvement_percent: float = Field(
        gt=0,
        le=100,
    )


class EvaluationEvidence(SelectionModel):
    """Metrics calculated on a specified evaluation partition."""

    scope: ForecastScope

    model_id: str = Field(min_length=1)

    method: ForecastMethod

    phase: EvaluationPhase

    target_set_id: str = Field(min_length=1)

    expected_targets: int = Field(gt=0)

    scored_targets: int = Field(gt=0)

    mae: float = Field(ge=0)

    rmse: float = Field(ge=0)

    @model_validator(mode="after")
    def validate_counts(self) -> "EvaluationEvidence":
        """Reject impossible evaluation counts."""

        if self.scored_targets > self.expected_targets:
            raise ValueError("Scored targets cannot exceed expected targets.")

        return self

    @property
    def coverage(self) -> float:
        """Return achieved evaluation coverage."""

        return self.scored_targets / self.expected_targets


class SelectionDecision(SelectionModel):
    """Auditable result of forecasting method selection."""

    scope: ForecastScope

    policy_version: str

    status: SelectionStatus

    selected_method: ForecastMethod | None = None

    selected_model_id: str | None = None

    validation_improvement_percent: float | None = None

    independent_improvement_percent: float | None = None

    baseline_rejection_reasons: tuple[str, ...] = ()

    ml_rejection_reasons: tuple[str, ...] = ()

    production_approval: Literal[False] = False


def calculate_improvement(
    candidate_mae: float,
    baseline_mae: float,
) -> float | None:
    """Calculate percentage improvement over persistence."""

    if baseline_mae <= 0:
        return None

    return ((baseline_mae - candidate_mae) / baseline_mae) * 100.0


def _check_evidence(
    evidence: EvaluationEvidence | None,
    *,
    scope: ForecastScope,
    policy: QualificationPolicy,
    method: ForecastMethod,
    phase: EvaluationPhase,
) -> list[str]:
    """Check evaluation identity and evidence sufficiency."""

    prefix = phase.lower()

    if evidence is None:
        return [f"{prefix}_evidence_missing"]

    reasons: list[str] = []

    if evidence.scope != scope:
        reasons.append(f"{prefix}_scope_mismatch")

    if evidence.method != method:
        reasons.append(f"{prefix}_method_mismatch")

    if evidence.phase != phase:
        reasons.append(f"{prefix}_phase_mismatch")

    if evidence.scored_targets < policy.minimum_examples:
        reasons.append(f"{prefix}_insufficient_examples")

    if evidence.coverage < policy.minimum_coverage:
        reasons.append(f"{prefix}_insufficient_coverage")

    return reasons


def _check_accuracy(
    evidence: EvaluationEvidence | None,
    *,
    policy: QualificationPolicy,
    phase: EvaluationPhase,
) -> list[str]:
    """Check absolute forecasting error requirements."""

    if evidence is None:
        return []

    prefix = phase.lower()

    reasons: list[str] = []

    if evidence.mae > policy.maximum_mae:
        reasons.append(f"{prefix}_maximum_mae_exceeded")

    if evidence.rmse > policy.maximum_rmse:
        reasons.append(f"{prefix}_maximum_rmse_exceeded")

    return reasons


def _check_evidence_pair(
    validation: EvaluationEvidence | None,
    independent_test: EvaluationEvidence | None,
    *,
    scope: ForecastScope,
    policy: QualificationPolicy,
    method: ForecastMethod,
) -> list[str]:
    """Check that both evaluation phases are consistent."""

    reasons = _check_evidence(
        validation,
        scope=scope,
        policy=policy,
        method=method,
        phase="VALIDATION",
    )

    reasons.extend(
        _check_evidence(
            independent_test,
            scope=scope,
            policy=policy,
            method=method,
            phase="INDEPENDENT_TEST",
        )
    )

    if validation is None or independent_test is None:
        return reasons

    if validation.model_id != independent_test.model_id:
        reasons.append("evaluation_model_identity_mismatch")

    if validation.target_set_id == independent_test.target_set_id:
        reasons.append("evaluation_target_set_reused")

    return reasons


def _compare_with_baseline(
    candidate: EvaluationEvidence,
    baseline: EvaluationEvidence,
    *,
    policy: QualificationPolicy,
) -> tuple[float | None, list[str]]:
    """Compare candidate and persistence on identical targets."""

    prefix = candidate.phase.lower()

    reasons: list[str] = []

    if candidate.target_set_id != baseline.target_set_id:
        reasons.append(f"{prefix}_target_set_mismatch")

    if candidate.expected_targets != baseline.expected_targets:
        reasons.append(f"{prefix}_expected_target_count_mismatch")

    if candidate.scored_targets != baseline.scored_targets:
        reasons.append(f"{prefix}_scored_target_count_mismatch")

    if reasons:
        return None, reasons

    improvement = calculate_improvement(
        candidate.mae,
        baseline.mae,
    )

    if improvement is None:
        reasons.append(f"{prefix}_zero_baseline_error")

        return None, reasons

    if improvement < policy.minimum_improvement_percent:
        reasons.append(f"{prefix}_insufficient_improvement")

    return improvement, reasons


def select_forecast_method(
    *,
    scope: ForecastScope,
    policy: QualificationPolicy,
    baseline_validation: EvaluationEvidence | None = None,
    baseline_test: EvaluationEvidence | None = None,
    ml_validation: EvaluationEvidence | None = None,
    ml_test: EvaluationEvidence | None = None,
) -> SelectionDecision:
    """Qualify a nominated ML model or independently tested baseline.

    The ML model must already have been nominated using validation
    data only.

    Independent test results must not be used to search through
    additional ML candidates.

    Selection results represent research qualification only.
    """

    baseline_evidence_reasons = _check_evidence_pair(
        baseline_validation,
        baseline_test,
        scope=scope,
        policy=policy,
        method="PERSISTENCE",
    )

    baseline_reasons = list(baseline_evidence_reasons)

    baseline_reasons.extend(
        _check_accuracy(
            baseline_validation,
            policy=policy,
            phase="VALIDATION",
        )
    )

    baseline_reasons.extend(
        _check_accuracy(
            baseline_test,
            policy=policy,
            phase="INDEPENDENT_TEST",
        )
    )

    ml_reasons = _check_evidence_pair(
        ml_validation,
        ml_test,
        scope=scope,
        policy=policy,
        method="ML",
    )

    ml_reasons.extend(
        _check_accuracy(
            ml_validation,
            policy=policy,
            phase="VALIDATION",
        )
    )

    ml_reasons.extend(
        _check_accuracy(
            ml_test,
            policy=policy,
            phase="INDEPENDENT_TEST",
        )
    )

    validation_improvement = None
    independent_improvement = None

    if baseline_evidence_reasons:
        ml_reasons.append("qualified_comparison_evidence_unavailable")

    if (
        not ml_reasons
        and not baseline_evidence_reasons
        and ml_validation is not None
        and ml_test is not None
        and baseline_validation is not None
        and baseline_test is not None
    ):
        validation_improvement, validation_reasons = _compare_with_baseline(
            ml_validation,
            baseline_validation,
            policy=policy,
        )

        independent_improvement, independent_reasons = _compare_with_baseline(
            ml_test,
            baseline_test,
            policy=policy,
        )

        ml_reasons.extend(validation_reasons)
        ml_reasons.extend(independent_reasons)

    common_fields = {
        "scope": scope,
        "policy_version": policy.policy_version,
        "validation_improvement_percent": (validation_improvement),
        "independent_improvement_percent": (independent_improvement),
        "baseline_rejection_reasons": tuple(baseline_reasons),
        "ml_rejection_reasons": tuple(ml_reasons),
    }

    if not ml_reasons and ml_test is not None:
        return SelectionDecision(
            **common_fields,
            status="RESEARCH_QUALIFIED",
            selected_method="ML",
            selected_model_id=ml_test.model_id,
        )

    if not baseline_reasons and baseline_test is not None:
        return SelectionDecision(
            **common_fields,
            status="RESEARCH_QUALIFIED",
            selected_method="PERSISTENCE",
            selected_model_id=baseline_test.model_id,
        )

    return SelectionDecision(
        **common_fields,
        status="UNAVAILABLE",
    )
