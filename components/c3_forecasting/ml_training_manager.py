
"""Train and compare C3 forecasting candidates."""

from collections import defaultdict
from dataclasses import dataclass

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


@dataclass(frozen=True, slots=True)
class CandidateEvaluation:
    """Validation result for one fitted candidate."""

    model: FittedMLModel

    metrics: ForecastMetrics

    paired_examples: int

    paired_persistence_mae: float | None

    paired_candidate_mae: float | None

    improvement_percent: float | None

    clipped_predictions: int

    eligible_for_selection: bool

    rejection_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GroupTrainingResult:
    """Training outcome for one sensor and horizon."""

    group: MLTrainingGroup

    candidates: tuple[CandidateEvaluation, ...]

    selected_candidate: CandidateEvaluation | None

    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MLTrainingResult:
    """Complete candidate training results."""

    groups: tuple[GroupTrainingResult, ...]

    production_approval: bool = False

    @property
    def trained_models(self) -> int:

        return sum(
            len(group.candidates)
            for group in self.groups
        )

    @property
    def selected_models(self) -> int:

        return sum(
            group.selected_candidate is not None
            for group in self.groups
        )

    def summary(self) -> dict:

        return {
            "trained_models": self.trained_models,

            "selected_models": self.selected_models,

            "production_approval": (
                self.production_approval
            ),

            "groups": [
                {
                    "source_origin": (
                        result.group
                        .source_origin.value
                    ),

                    "zone_id": (
                        result.group.zone_id
                    ),

                    "sensor_instance_id": (
                        result.group
                        .sensor_instance_id
                    ),

                    "family": result.group.family,

                    "horizon_seconds": (
                        result.group
                        .horizon_seconds
                    ),

                    "selected_candidate": (
                        result.selected_candidate
                        .model.model_name
                        if result.selected_candidate
                        is not None
                        else None
                    ),

                    "issues": list(result.issues),

                    "candidates": [
                        {
                            "model": (
                                candidate.model
                                .model_name
                            ),

                            "training_examples": (
                                candidate.model
                                .training_examples
                            ),

                            "feature_count": len(
                                candidate.model
                                .feature_columns
                            ),

                            "validation_examples": (
                                candidate.metrics
                                .total_examples
                            ),

                            "coverage": (
                                candidate.metrics
                                .coverage
                            ),

                            "mae": (
                                candidate.metrics.mae
                            ),

                            "rmse": (
                                candidate.metrics.rmse
                            ),

                            "bias": (
                                candidate.metrics.bias
                            ),

                            "paired_examples": (
                                candidate
                                .paired_examples
                            ),

                            "paired_persistence_mae": (
                                candidate
                                .paired_persistence_mae
                            ),

                            "paired_candidate_mae": (
                                candidate
                                .paired_candidate_mae
                            ),

                            "improvement_percent": (
                                candidate
                                .improvement_percent
                            ),

                            "clipped_predictions": (
                                candidate
                                .clipped_predictions
                            ),

                            "eligible_for_selection": (
                                candidate
                                .eligible_for_selection
                            ),

                            "rejection_reasons": list(
                                candidate
                                .rejection_reasons
                            ),
                        }
                        for candidate
                        in result.candidates
                    ],
                }
                for result in self.groups
            ],
        }


class MLTrainingManager:
    """Train candidates and select using validation only."""

    def __init__(
        self,
        forecaster: MLForecaster,
        baseline: BaselineForecaster,
    ) -> None:

        self.forecaster = forecaster
        self.baseline = baseline

        if (
            "persistence"
            not in baseline.config.enabled_models
        ):
            raise ValueError(
                "Persistence baseline is required"
            )

        if (
            forecaster.registry.version
            != baseline.registry.version
        ):
            raise ValueError(
                "Baseline and ML registry versions differ"
            )

    def _evaluate_candidate(
        self,
        model: FittedMLModel,
        validation,
    ) -> CandidateEvaluation:

        actual_values = []

        predicted_values = []

        paired_actual = []

        paired_baseline = []

        paired_candidate = []

        clipped_predictions = 0

        for example in validation:

            prediction = self.forecaster.predict(
                model,

                features=example.features,

                group=MLTrainingGroup.from_example(
                    example
                ),
            )

            actual_values.append(
                example.target_value
            )

            predicted_values.append(
                prediction.predicted_value
            )

            if prediction.was_clipped:
                clipped_predictions += 1

            sensor_features = {
                name.removeprefix("sensor__"): value
                for name, value
                in example.features.items()
                if name.startswith("sensor__")
            }

            persistence = self.baseline.predict(
                "persistence",

                features=sensor_features,

                family=example.family,

                horizon_seconds=(
                    example.horizon_seconds
                ),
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
            actual_values,
            predicted_values,
        )

        baseline_metrics = (
            calculate_forecast_metrics(
                paired_actual,
                paired_baseline,
            )
        )

        candidate_metrics = (
            calculate_forecast_metrics(
                paired_actual,
                paired_candidate,
            )
        )

        improvement = calculate_mae_improvement(
            baseline_metrics.mae,
            candidate_metrics.mae,
        )

        reasons = []

        config = self.forecaster.config

        if (
            metrics.coverage is None
            or metrics.coverage
            < config.minimum_validation_coverage
        ):
            reasons.append(
                "insufficient_prediction_coverage"
            )

        if (
            len(paired_actual)
            < config.minimum_validation_examples
        ):
            reasons.append(
                "insufficient_paired_examples"
            )

        if (
            len(paired_actual)
            / len(validation)
            < config.minimum_validation_coverage
        ):
            reasons.append(
                "insufficient_paired_coverage"
            )

        if (
            improvement is None
            or improvement
            < config.minimum_improvement_percent
        ):
            reasons.append(
                "insufficient_improvement_over_persistence"
            )

        return CandidateEvaluation(
            model=model,
            metrics=metrics,
            paired_examples=len(paired_actual),
            paired_persistence_mae=(
                baseline_metrics.mae
            ),
            paired_candidate_mae=(
                candidate_metrics.mae
            ),
            improvement_percent=improvement,
            clipped_predictions=(
                clipped_predictions
            ),
            eligible_for_selection=not reasons,
            rejection_reasons=tuple(reasons),
        )

    def train(
        self,
        split: DatasetSplit,
    ) -> MLTrainingResult:
        """Fit on training and select on validation."""

        training_groups = defaultdict(list)

        validation_groups = defaultdict(list)

        training_boundary = split.validation_start

        validation_boundary = split.test_start

        for example in split.train.examples:

            validate_training_example(
                example,
                split.label_cutoff,
            )

            if (
                example.source_origin
                != split.source_origin
            ):
                raise ValueError(
                    "Training source origin mismatch"
                )

            if (
                example.dataset_version
                != split.dataset_version
            ):
                raise ValueError(
                    "Training dataset version mismatch"
                )

            if (
                example.forecast_origin
                >= training_boundary
                or example.target_stored_at
                >= training_boundary
            ):
                raise ValueError(
                    "Training evidence crosses validation boundary"
                )

            training_groups[
                MLTrainingGroup.from_example(
                    example
                )
            ].append(example)

        for example in split.validation.examples:

            validate_training_example(
                example,
                split.label_cutoff,
            )

            if (
                example.source_origin
                != split.source_origin
            ):
                raise ValueError(
                    "Validation source origin mismatch"
                )

            if (
                example.dataset_version
                != split.dataset_version
            ):
                raise ValueError(
                    "Validation dataset version mismatch"
                )

            if (
                example.forecast_origin
                < training_boundary
                or example.forecast_origin
                >= validation_boundary
                or example.target_stored_at
                >= validation_boundary
            ):
                raise ValueError(
                    "Validation evidence crosses partition boundary"
                )

            validation_groups[
                MLTrainingGroup.from_example(
                    example
                )
            ].append(example)

        results = []

        config = self.forecaster.config

        for group, training in training_groups.items():

            validation = validation_groups.get(
                group,
                [],
            )

            issues = []

            candidates = []

            validation_origins = {
                example.forecast_origin
                for example in validation
            }

            if (
                len(validation)
                < config.minimum_validation_examples
                or len(validation_origins)
                < config.minimum_validation_origins
            ):

                results.append(
                    GroupTrainingResult(
                        group=group,
                        candidates=(),
                        selected_candidate=None,
                        issues=(
                            "insufficient_validation_data",
                        ),
                    )
                )

                continue

            if (
                len(validation_origins)
                != len(validation)
            ):
                raise ValueError(
                    "Duplicate validation origins in group"
                )

            for model_name in config.enabled_models:

                try:

                    fitted = self.forecaster.fit(
                        model_name,
                        training,
                    )

                    evaluation = (
                        self._evaluate_candidate(
                            fitted,
                            validation,
                        )
                    )

                    candidates.append(evaluation)

                except ValueError as error:

                    issues.append(
                        f"{model_name}: {error}"
                    )

            selectable = [
                candidate
                for candidate in candidates
                if candidate.eligible_for_selection
            ]

            selected = (
                min(
                    selectable,
                    key=lambda candidate: (
                        candidate.paired_candidate_mae,
                        -candidate.metrics.coverage,
                        candidate.model.model_name,
                    ),
                )
                if selectable
                else None
            )

            results.append(
                GroupTrainingResult(
                    group=group,
                    candidates=tuple(candidates),
                    selected_candidate=selected,
                    issues=tuple(issues),
                )
            )

        return MLTrainingResult(
            groups=tuple(results),
            production_approval=False,
        )
