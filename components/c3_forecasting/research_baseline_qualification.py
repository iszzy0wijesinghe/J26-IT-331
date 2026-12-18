"""Independent persistence qualification for GeoNex C3 research."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from components.c3_forecasting.forecast_metrics import (
    calculate_forecast_metrics,
)
from components.c3_forecasting.forecast_selection import (
    EvaluationEvidence,
    EvaluationPhase,
    ForecastScope,
    QualificationPolicy,
    SelectionDecision,
    select_forecast_method,
)

if TYPE_CHECKING:
    from components.c3_forecasting.baseline_forecasting import (
        BaselineForecaster,
    )
    from components.c3_forecasting.research_test_evaluator import (
        ResearchMLInput,
    )


@dataclass(frozen=True, slots=True)
class BaselinePartitionResult:
    """Persistence performance for one evaluation partition."""

    phase: EvaluationPhase

    expected_examples: int

    scored_examples: int

    unique_targets: int

    unique_origins: int

    mae: float | None

    rmse: float | None

    coverage: float

    target_set_id: str | None

    evidence: EvaluationEvidence | None

    issues: tuple[str, ...]

    def summary(self) -> dict:
        """Return a JSON-compatible summary."""

        return {
            "phase": self.phase,
            "expected_examples": self.expected_examples,
            "scored_examples": self.scored_examples,
            "unique_targets": self.unique_targets,
            "unique_origins": self.unique_origins,
            "mae": self.mae,
            "rmse": self.rmse,
            "coverage": self.coverage,
            "target_set_id": self.target_set_id,
            "evidence": (
                self.evidence.model_dump(mode="json") if self.evidence is not None else None
            ),
            "issues": list(self.issues),
        }


@dataclass(frozen=True, slots=True)
class BaselineQualificationResult:
    """Independent qualification of one persistence group."""

    scope: ForecastScope

    validation: BaselinePartitionResult

    independent_test: BaselinePartitionResult

    decision: SelectionDecision

    def summary(self) -> dict:
        """Serialize the complete qualification result."""

        return {
            "scope": self.scope.model_dump(mode="json"),
            "validation": self.validation.summary(),
            "independent_test": (self.independent_test.summary()),
            "decision": self.decision.model_dump(mode="json"),
            "assessment_context": "RETROSPECTIVE",
            "production_approval": False,
        }


def _target_identity(
    item: ResearchMLInput,
) -> tuple[str, str]:
    """Identify a forecast origin and its observed target."""

    return (
        item.forecast_origin.isoformat(),
        str(item.target_event_id),
    )


def _target_set_digest(
    identities: Sequence[tuple[str, str]],
) -> str:
    """Calculate a deterministic scored-target fingerprint."""

    payload = json.dumps(
        sorted(identities),
        ensure_ascii=False,
        separators=(",", ":"),
    )

    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_group(
    examples: Sequence[ResearchMLInput],
    *,
    scope: ForecastScope,
) -> None:
    """Reject mixed forecasting groups and duplicate examples."""

    if not examples:
        return

    expected_group = examples[0].group

    identities = set()

    for item in examples:
        group = item.group

        if group != expected_group:
            raise ValueError("Mixed research forecasting groups")

        if (
            group.zone_id != scope.zone_id
            or group.sensor_instance_id != scope.sensor_instance_id
            or group.family != scope.family
            or group.canonical_unit != scope.unit
            or group.horizon_seconds != scope.horizon_seconds
        ):
            raise ValueError("Research forecasting scope mismatch")

        if item.forecast_origin.tzinfo is None or item.forecast_origin.utcoffset() is None:
            raise ValueError("Forecast origin must be timezone-aware")

        identity = _target_identity(item)

        if identity in identities:
            raise ValueError("Duplicate research evaluation example")

        identities.add(identity)

        if not math.isfinite(item.target_value):
            raise ValueError("Non-finite research target")


def _validate_partition_separation(
    validation_examples: Sequence[ResearchMLInput],
    test_examples: Sequence[ResearchMLInput],
) -> None:
    """Check separation between validation and test targets."""

    if not validation_examples or not test_examples:
        return

    latest_validation_origin = max(item.forecast_origin for item in validation_examples)

    earliest_test_origin = min(item.forecast_origin for item in test_examples)

    if latest_validation_origin >= earliest_test_origin:
        raise ValueError("Validation and test origins overlap")

    validation_targets = {str(item.target_event_id) for item in validation_examples}

    test_targets = {str(item.target_event_id) for item in test_examples}

    if validation_targets.intersection(test_targets):
        raise ValueError("Validation and test target observations overlap")

    if validation_examples[0].group != test_examples[0].group:
        raise ValueError("Validation and test group identity mismatch")


def evaluate_persistence_partition(
    *,
    examples: Sequence[ResearchMLInput],
    baseline: BaselineForecaster,
    scope: ForecastScope,
    policy: QualificationPolicy,
    phase: EvaluationPhase,
    model_id: str,
) -> BaselinePartitionResult:
    """Evaluate persistence on one chronological partition."""

    _validate_group(
        examples,
        scope=scope,
    )

    actual: list[float] = []

    predicted: list[float] = []

    identities: list[tuple[str, str]] = []

    scored_targets: set[str] = set()

    scored_origins = set()

    issues: list[str] = []

    for item in examples:
        features = {
            name.removeprefix("sensor__"): value
            for name, value in item.features.items()
            if name.startswith("sensor__")
        }

        prediction = baseline.predict(
            "persistence",
            features=features,
            family=item.family,
            horizon_seconds=item.horizon_seconds,
        )

        if not prediction.is_available:
            continue

        value = prediction.predicted_value

        if value is None or isinstance(value, bool) or not math.isfinite(value):
            raise ValueError("Invalid available persistence prediction")

        actual.append(float(item.target_value))

        predicted.append(float(value))

        identities.append(_target_identity(item))

        scored_targets.add(str(item.target_event_id))

        scored_origins.add(item.forecast_origin)

    expected_count = len(examples)

    scored_count = len(predicted)

    coverage = scored_count / expected_count if expected_count else 0.0

    if expected_count == 0:
        issues.append("empty_evaluation_partition")

    if scored_count == 0:
        issues.append("no_available_predictions")

    if scored_count < policy.minimum_examples:
        issues.append("insufficient_scored_examples")

    if len(scored_targets) < policy.minimum_examples:
        issues.append("insufficient_unique_targets")

    if len(scored_origins) < policy.minimum_examples:
        issues.append("insufficient_unique_origins")

    if coverage < policy.minimum_coverage:
        issues.append("insufficient_coverage")

    mae = None

    rmse = None

    target_set_id = None

    evidence = None

    if scored_count:
        metrics = calculate_forecast_metrics(
            actual,
            predicted,
        )

        mae = metrics.mae

        rmse = metrics.rmse

        target_set_id = _target_set_digest(identities)

        if mae is None or rmse is None or not math.isfinite(mae) or not math.isfinite(rmse):
            issues.append("invalid_evaluation_metrics")

        if not issues:
            evidence = EvaluationEvidence(
                scope=scope,
                model_id=model_id,
                method="PERSISTENCE",
                phase=phase,
                target_set_id=target_set_id,
                expected_targets=expected_count,
                scored_targets=scored_count,
                mae=float(mae),
                rmse=float(rmse),
            )

    return BaselinePartitionResult(
        phase=phase,
        expected_examples=expected_count,
        scored_examples=scored_count,
        unique_targets=len(scored_targets),
        unique_origins=len(scored_origins),
        mae=mae,
        rmse=rmse,
        coverage=coverage,
        target_set_id=target_set_id,
        evidence=evidence,
        issues=tuple(issues),
    )


def qualify_research_persistence(
    *,
    validation_examples: Sequence[ResearchMLInput],
    test_examples: Sequence[ResearchMLInput],
    baseline: BaselineForecaster,
    scope: ForecastScope,
    policy: QualificationPolicy,
    model_id: str,
) -> BaselineQualificationResult:
    """Independently qualify persistence for one forecast scope."""

    _validate_group(
        validation_examples,
        scope=scope,
    )

    _validate_group(
        test_examples,
        scope=scope,
    )

    _validate_partition_separation(
        validation_examples,
        test_examples,
    )

    validation = evaluate_persistence_partition(
        examples=validation_examples,
        baseline=baseline,
        scope=scope,
        policy=policy,
        phase="VALIDATION",
        model_id=model_id,
    )

    independent_test = evaluate_persistence_partition(
        examples=test_examples,
        baseline=baseline,
        scope=scope,
        policy=policy,
        phase="INDEPENDENT_TEST",
        model_id=model_id,
    )

    decision = select_forecast_method(
        scope=scope,
        policy=policy,
        baseline_validation=validation.evidence,
        baseline_test=independent_test.evidence,
    )

    return BaselineQualificationResult(
        scope=scope,
        validation=validation,
        independent_test=independent_test,
        decision=decision,
    )
