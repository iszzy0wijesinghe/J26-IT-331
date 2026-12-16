
"""Independent test evaluation for GeoNex C3 forecasting."""

import math
from dataclasses import asdict, dataclass
from datetime import timedelta

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.dataset_splitter import (
    DatasetSplit,
    validate_training_example,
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
from components.c3_forecasting.ml_training_manager import (
    MLTrainingResult,
)


@dataclass(frozen=True, slots=True)
class IndependentTestEvaluation:
    """Independent evaluation of a selected model."""

    group: MLTrainingGroup
    model_name: str
    model_version: str

    metrics: ForecastMetrics

    unique_test_origins: int

    paired_examples: int
    paired_coverage: float | None

    persistence_mae: float | None
    candidate_mae: float | None

    improvement_percent: float | None

    clipped_predictions: int

    passed_research_gate: bool

    rejection_reasons: tuple[str, ...]

    production_approval: bool = False

    def summary(self) -> dict:
        """Return serializable evaluation information."""

        result = asdict(self)

        result["group"]["source_origin"] = (
            self.group.source_origin.value
        )

        return result


@dataclass(frozen=True, slots=True)
class IndependentTestResult:
    """Results for all validation-selected candidates."""

    evaluations: tuple[IndependentTestEvaluation, ...]

    @property
    def evaluated_models(self) -> int:

        return len(self.evaluations)

    @property
    def passed_models(self) -> int:

        return sum(
            item.passed_research_gate
            for item in self.evaluations
        )

    def summary(self) -> dict:

        return {
            "evaluated_models": self.evaluated_models,
            "passed_models": self.passed_models,
            "production_approval": False,
            "evaluations": [
                item.summary()
                for item in self.evaluations
            ],
        }


class MLIndependentTestEvaluator:
    """Evaluate selected candidates on held-out targets."""

    def __init__(
        self,
        forecaster: MLForecaster,
        baseline: BaselineForecaster,
        *,
        minimum_test_examples: int = 30,
        minimum_test_origins: int = 10,
        minimum_test_coverage: float = 0.9,
        minimum_improvement_percent: float = 5.0,
    ) -> None:

        if minimum_test_examples < 1:
            raise ValueError(
                "Minimum test examples must be positive"
            )

        if minimum_test_origins < 1:
            raise ValueError(
                "Minimum test origins must be positive"
            )

        if (
            not math.isfinite(minimum_test_coverage)
            or not 0 < minimum_test_coverage <= 1
        ):
            raise ValueError(
                "Test coverage must be within (0, 1]"
            )

        if (
            not math.isfinite(minimum_improvement_percent)
            or not 0 <= minimum_improvement_percent <= 100
        ):
            raise ValueError(
                "Invalid improvement requirement"
            )

        if "persistence" not in baseline.config.enabled_models:
            raise ValueError(
                "Persistence baseline is required"
            )

        if (
            forecaster.registry.version
            != baseline.registry.version
        ):
            raise ValueError(
                "Registry versions do not match"
            )

        self.forecaster = forecaster
        self.baseline = baseline

        self.minimum_test_examples = (
            minimum_test_examples
        )

        self.minimum_test_origins = (
            minimum_test_origins
        )

        self.minimum_test_coverage = (
            minimum_test_coverage
        )

        self.minimum_improvement_percent = (
            minimum_improvement_percent
        )

    def _validate_split(
        self,
        split: DatasetSplit,
    ) -> None:
        """Recheck chronological evidence boundaries."""

        if split.validation_start >= split.test_start:
            raise ValueError(
                "Invalid chronological split boundaries"
            )

        embargo = timedelta(
            seconds=split.embargo_seconds
        )

        train_boundary = (
            split.validation_start - embargo
        )

        validation_boundary = (
            split.test_start - embargo
        )

        seen = set()

        for partition in (
            split.train,
            split.validation,
            split.test,
        ):

            for example in partition.examples:

                validate_training_example(
                    example,
                    split.label_cutoff,
                )

                if (
                    example.source_origin
                    != split.source_origin
                ):
                    raise ValueError(
                        "Mixed source origins"
                    )

                if (
                    example.dataset_version
                    != split.dataset_version
                ):
                    raise ValueError(
                        "Mixed dataset versions"
                    )

                key = (
                    example.zone_id,
                    example.sensor_instance_id,
                    example.forecast_origin,
                    example.horizon_seconds,
                )

                if key in seen:
                    raise ValueError(
                        "Duplicate partition example"
                    )

                seen.add(key)

                origin = example.forecast_origin

                if partition.name == "train":

                    if (
                        origin >= train_boundary
                        or example.target_stored_at
                        >= train_boundary
                    ):
                        raise ValueError(
                            "Training boundary leakage"
                        )

                elif partition.name == "validation":

                    if (
                        origin < split.validation_start
                        or origin >= validation_boundary
                        or example.target_stored_at
                        >= validation_boundary
                    ):
                        raise ValueError(
                            "Validation boundary leakage"
                        )

                elif partition.name == "test":

                    if origin < split.test_start:
                        raise ValueError(
                            "Test example precedes test boundary"
                        )

                else:
                    raise ValueError(
                        "Unknown partition name"
                    )

    def _evaluate_model(
        self,
        model: FittedMLModel,
        split: DatasetSplit,
    ) -> IndependentTestEvaluation:

        examples = [
            example
            for example in split.test.examples
            if (
                MLTrainingGroup.from_example(example)
                == model.group
            )
        ]

        actual = []
        predicted = []

        paired_actual = []
        paired_baseline = []
        paired_candidate = []

        clipped = 0

        for example in examples:

            if (
                model.minimum is not None
                and example.target_value < model.minimum
            ):
                raise ValueError(
                    "Test target below measurement bounds"
                )

            if (
                model.maximum is not None
                and example.target_value > model.maximum
            ):
                raise ValueError(
                    "Test target above measurement bounds"
                )

            prediction = self.forecaster.predict(
                model,
                features=example.features,
                group=model.group,
            )

            actual.append(example.target_value)

            predicted.append(
                prediction.predicted_value
            )

            clipped += int(prediction.was_clipped)

            sensor_features = {
                name.removeprefix("sensor__"): value
                for name, value in example.features.items()
                if name.startswith("sensor__")
            }

            persistence = self.baseline.predict(
                "persistence",
                features=sensor_features,
                family=example.family,
                horizon_seconds=example.horizon_seconds,
            )

            if (
                prediction.is_available
                and persistence.is_available
            ):

                paired_actual.append(
                    example.target_value
                )

                paired_baseline.append(
                    persistence.predicted_value
                )

                paired_candidate.append(
                    prediction.predicted_value
                )

        metrics = calculate_forecast_metrics(
            actual,
            predicted,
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

        unique_origins = len(
            {
                example.forecast_origin
                for example in examples
            }
        )

        paired_coverage = (
            len(paired_actual) / len(examples)
            if examples
            else None
        )

        reasons = []

        if len(examples) < self.minimum_test_examples:
            reasons.append(
                "insufficient_test_examples"
            )

        if unique_origins < self.minimum_test_origins:
            reasons.append(
                "insufficient_test_origins"
            )

        if (
            metrics.coverage is None
            or metrics.coverage
            < self.minimum_test_coverage
        ):
            reasons.append(
                "insufficient_test_coverage"
            )

        if (
            len(paired_actual)
            < self.minimum_test_examples
        ):
            reasons.append(
                "insufficient_paired_examples"
            )

        if (
            paired_coverage is None
            or paired_coverage
            < self.minimum_test_coverage
        ):
            reasons.append(
                "insufficient_paired_coverage"
            )

        if (
            improvement is None
            or improvement
            < self.minimum_improvement_percent
        ):
            reasons.append(
                "insufficient_test_improvement"
            )

        return IndependentTestEvaluation(
            group=model.group,
            model_name=model.model_name,
            model_version=model.model_version,
            metrics=metrics,
            unique_test_origins=unique_origins,
            paired_examples=len(paired_actual),
            paired_coverage=paired_coverage,
            persistence_mae=baseline_metrics.mae,
            candidate_mae=candidate_metrics.mae,
            improvement_percent=improvement,
            clipped_predictions=clipped,
            passed_research_gate=not reasons,
            rejection_reasons=tuple(reasons),
            production_approval=False,
        )

    def evaluate(
        self,
        training_result: MLTrainingResult,
        split: DatasetSplit,
    ) -> IndependentTestResult:
        """Test validation-selected models only."""

        self._validate_split(split)

        evaluations = []

        for group_result in training_result.groups:

            selected = (
                group_result.selected_candidate
            )

            if selected is None:
                continue

            if not selected.eligible_for_selection:
                raise ValueError(
                    "Selected candidate did not pass validation"
                )

            if selected.model.group != group_result.group:
                raise ValueError(
                    "Selected model group mismatch"
                )

            evaluations.append(
                self._evaluate_model(
                    selected.model,
                    split,
                )
            )

        return IndependentTestResult(
            evaluations=tuple(evaluations)
        )
