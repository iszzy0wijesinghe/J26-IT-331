"""Independent retrospective model evaluation for GeoNex C3."""

import math
from dataclasses import asdict, dataclass
from statistics import fmean

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.forecast_metrics import (
    ForecastMetrics,
    calculate_forecast_metrics,
    calculate_mae_improvement,
)
from components.c3_forecasting.ml_forecasting import (
    FittedMLModel,
    MLForecaster,
    MLTrainingGroup,
)
from components.c3_forecasting.replay_features import (
    configuration_digest,
)
from components.c3_forecasting.research_experiment import (
    BoundResearchExperiment,
    verify_bound_experiment,
)
from components.c3_forecasting.research_ml_adapter import (
    ResearchMLInput,
)
from components.c3_forecasting.research_splitter import (
    ResearchDatasetSplit,
)


@dataclass(frozen=True, slots=True)
class ResearchEvaluationPolicy:
    """Preliminary independent research requirements."""

    minimum_test_examples: int = 30
    minimum_unique_targets: int = 30
    minimum_test_origins: int = 10
    minimum_coverage: float = 0.90
    minimum_improvement_percent: float = 5.0

    def __post_init__(self):
        for value in (
            self.minimum_test_examples,
            self.minimum_unique_targets,
            self.minimum_test_origins,
        ):
            if type(value) is not int or value <= 0:
                raise ValueError("Sample requirements must be positive integers")

        if not math.isfinite(self.minimum_coverage) or not 0 < self.minimum_coverage <= 1:
            raise ValueError("Invalid coverage requirement")

        if (
            not math.isfinite(self.minimum_improvement_percent)
            or not 0 <= self.minimum_improvement_percent <= 100
        ):
            raise ValueError("Invalid improvement requirement")


@dataclass(frozen=True, slots=True)
class ResearchTestEvaluation:
    """Held-out performance for one selected candidate."""

    group: MLTrainingGroup
    model_name: str
    model_version: str

    metrics: ForecastMetrics
    exact_target_metrics: ForecastMetrics
    irregular_target_metrics: ForecastMetrics

    unique_origins: int
    unique_targets: int
    unique_paired_targets: int

    paired_examples: int
    paired_coverage: float

    persistence_mae: float | None
    candidate_mae: float | None
    improvement_percent: float | None

    mean_absolute_alignment_error_seconds: float | None
    maximum_absolute_alignment_error_seconds: float | None

    exact_target_count: int
    irregular_target_count: int
    clipped_predictions: int

    passed_research_gate: bool
    rejection_reasons: tuple[str, ...]

    production_approval: bool = False

    def summary(self) -> dict:
        result = asdict(self)

        result["group"]["source_origin"] = self.group.source_origin.value

        return result


@dataclass(frozen=True, slots=True)
class ResearchTestResult:
    """Independent evaluation of bound research models."""

    split_sha256: str

    policy: ResearchEvaluationPolicy

    evaluations: tuple[ResearchTestEvaluation, ...]

    assessment_context: str = "RETROSPECTIVE"

    production_approval: bool = False

    @property
    def evaluated_models(self) -> int:
        return len(self.evaluations)

    @property
    def passed_models(self) -> int:
        return sum(item.passed_research_gate for item in self.evaluations)

    def summary(self) -> dict:
        return {
            "split_sha256": self.split_sha256,
            "assessment_context": (self.assessment_context),
            "evaluation_policy": asdict(self.policy),
            "evaluated_models": self.evaluated_models,
            "passed_models": self.passed_models,
            "production_approval": False,
            "evaluations": [item.summary() for item in self.evaluations],
        }


class ResearchIndependentEvaluator:
    """Evaluate selected retrospective models only."""

    def __init__(
        self,
        forecaster: MLForecaster,
        baseline: BaselineForecaster,
        policy: ResearchEvaluationPolicy | None = None,
    ) -> None:

        self.forecaster = forecaster
        self.baseline = baseline

        self.policy = policy if policy is not None else ResearchEvaluationPolicy()

        if "persistence" not in baseline.config.enabled_models:
            raise ValueError("Persistence baseline required")

        if configuration_digest(forecaster.registry.config) != configuration_digest(
            baseline.registry.config
        ):
            raise ValueError("Forecasting registry mismatch")

    def _evaluate_model(
        self,
        model: FittedMLModel,
        examples: list[ResearchMLInput],
    ) -> ResearchTestEvaluation:

        actual = []
        predicted = []

        exact_actual = []
        exact_predicted = []

        irregular_actual = []
        irregular_predicted = []

        paired_actual = []
        paired_baseline = []
        paired_candidate = []

        paired_target_ids = set()

        alignment_errors = []

        clipped = 0

        for item in examples:
            value = item.target_value

            if model.minimum is not None and value < model.minimum:
                raise ValueError("Research target below physical bounds")

            if model.maximum is not None and value > model.maximum:
                raise ValueError("Research target above physical bounds")

            prediction = self.forecaster.predict(
                model,
                features=item.features,
                group=item.group,
            )

            actual.append(value)

            predicted.append(prediction.predicted_value)

            clipped += int(prediction.was_clipped)

            error = abs(item.research_example.alignment_error_seconds)

            alignment_errors.append(error)

            if error == 0:
                exact_actual.append(value)

                exact_predicted.append(prediction.predicted_value)

            else:
                irregular_actual.append(value)

                irregular_predicted.append(prediction.predicted_value)

            sensor_features = {
                name.removeprefix("sensor__"): value
                for name, value in item.features.items()
                if name.startswith("sensor__")
            }

            baseline = self.baseline.predict(
                "persistence",
                features=sensor_features,
                family=item.family,
                horizon_seconds=item.horizon_seconds,
            )

            if prediction.is_available and baseline.is_available:
                paired_actual.append(item.target_value)

                paired_candidate.append(prediction.predicted_value)

                paired_baseline.append(baseline.predicted_value)

                paired_target_ids.add(item.target_event_id)

        metrics = calculate_forecast_metrics(
            actual,
            predicted,
        )

        exact_metrics = calculate_forecast_metrics(
            exact_actual,
            exact_predicted,
        )

        irregular_metrics = calculate_forecast_metrics(
            irregular_actual,
            irregular_predicted,
        )

        baseline_metrics = calculate_forecast_metrics(
            paired_actual,
            paired_baseline,
        )

        candidate_metrics = calculate_forecast_metrics(
            paired_actual,
            paired_candidate,
        )

        improvement = calculate_mae_improvement(
            baseline_metrics.mae,
            candidate_metrics.mae,
        )

        unique_origins = len({item.forecast_origin for item in examples})

        unique_targets = len({item.target_event_id for item in examples})

        coverage = len(paired_actual) / len(examples) if examples else 0.0

        policy = self.policy

        reasons = []

        if len(examples) < policy.minimum_test_examples:
            reasons.append("insufficient_test_examples")

        if unique_targets < policy.minimum_unique_targets:
            reasons.append("insufficient_unique_targets")

        if unique_origins < policy.minimum_test_origins:
            reasons.append("insufficient_test_origins")

        if metrics.coverage is None or metrics.coverage < policy.minimum_coverage:
            reasons.append("insufficient_prediction_coverage")

        if coverage < policy.minimum_coverage:
            reasons.append("insufficient_paired_coverage")

        if len(paired_actual) < policy.minimum_test_examples:
            reasons.append("insufficient_paired_examples")

        if len(paired_target_ids) < policy.minimum_unique_targets:
            reasons.append("insufficient_unique_paired_targets")

        if improvement is None or improvement < policy.minimum_improvement_percent:
            reasons.append("insufficient_improvement_over_persistence")

        return ResearchTestEvaluation(
            group=model.group,
            model_name=model.model_name,
            model_version=model.model_version,
            metrics=metrics,
            exact_target_metrics=exact_metrics,
            irregular_target_metrics=irregular_metrics,
            unique_origins=unique_origins,
            unique_targets=unique_targets,
            unique_paired_targets=len(paired_target_ids),
            paired_examples=len(paired_actual),
            paired_coverage=coverage,
            persistence_mae=baseline_metrics.mae,
            candidate_mae=candidate_metrics.mae,
            improvement_percent=improvement,
            mean_absolute_alignment_error_seconds=(
                fmean(alignment_errors) if alignment_errors else None
            ),
            maximum_absolute_alignment_error_seconds=(
                max(alignment_errors) if alignment_errors else None
            ),
            exact_target_count=len(exact_actual),
            irregular_target_count=len(irregular_actual),
            clipped_predictions=clipped,
            passed_research_gate=not reasons,
            rejection_reasons=tuple(reasons),
        )

    def evaluate(
        self,
        experiment: BoundResearchExperiment,
        split: ResearchDatasetSplit,
    ) -> ResearchTestResult:

        verify_bound_experiment(
            experiment,
            split,
        )

        if configuration_digest(self.forecaster.registry.config) != split.dataset.registry_sha256:
            raise ValueError("Research registry snapshot mismatch")

        test_groups = {}

        for example in split.test.examples:
            item = ResearchMLInput(example)

            test_groups.setdefault(
                item.group,
                [],
            ).append(item)

        evaluations = []

        evaluated_groups = set()

        for group in experiment.training_result.groups:
            selected = group.selected_candidate

            if selected is None:
                continue

            if not selected.eligible_for_selection:
                raise ValueError("Candidate did not pass validation")

            if selected.model.group != group.group:
                raise ValueError("Selected model group mismatch")

            if group.group in evaluated_groups:
                raise ValueError("Duplicate evaluation group")

            evaluated_groups.add(group.group)

            evaluations.append(
                self._evaluate_model(
                    selected.model,
                    test_groups.get(
                        group.group,
                        [],
                    ),
                )
            )

        return ResearchTestResult(
            split_sha256=experiment.split_sha256,
            policy=self.policy,
            evaluations=tuple(evaluations),
        )
