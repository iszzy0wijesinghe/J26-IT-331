
"""Evaluation of C3 baseline forecasting algorithms."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
    BaselinePrediction,
)
from components.c3_forecasting.dataset_builder import (
    TrainingExample,
)
from components.c3_forecasting.forecast_metrics import (
    ForecastMetrics,
    calculate_forecast_metrics,
    calculate_mae_improvement,
)
from shared.enums import SourceOrigin


@dataclass(frozen=True, slots=True)
class EvaluationGroup:
    """Comparable measurement family and horizon."""

    source_origin: SourceOrigin

    zone_id: str

    sensor_instance_id: str

    family: str

    canonical_unit: str

    calibration_version: str

    horizon_seconds: int


@dataclass(frozen=True, slots=True)
class EvaluatedPrediction:
    """Prediction paired with its independent actual target."""

    example: TrainingExample

    prediction: BaselinePrediction


@dataclass(frozen=True, slots=True)
class BaselineEvaluation:
    """Evaluation statistics for one model and group."""

    group: EvaluationGroup

    model_name: str

    metrics: ForecastMetrics

    clipped_predictions: int

    paired_examples: int

    paired_baseline_mae: float | None

    paired_candidate_mae: float | None

    improvement_over_persistence_percent: float | None


@dataclass(frozen=True, slots=True)
class BaselineEvaluationResult:
    """Complete baseline forecasting evaluation."""

    evaluations: tuple[BaselineEvaluation, ...]

    predictions: tuple[EvaluatedPrediction, ...]

    @property
    def total_predictions(self) -> int:

        return len(self.predictions)

    def summary(self) -> list[dict]:

        return [
            {
                "source_origin": (
                    result.group.source_origin.value
                ),

                "zone_id": result.group.zone_id,

                "sensor_instance_id": (
                    result.group.sensor_instance_id
                ),

                "family": result.group.family,

                "unit": result.group.canonical_unit,

                "calibration_version": (
                    result.group.calibration_version
                ),

                "horizon_seconds": (
                    result.group.horizon_seconds
                ),

                "model": result.model_name,

                "total_examples": (
                    result.metrics.total_examples
                ),

                "evaluated_examples": (
                    result.metrics.evaluated_examples
                ),

                "coverage": result.metrics.coverage,

                "mae": result.metrics.mae,

                "rmse": result.metrics.rmse,

                "bias": result.metrics.bias,

                "maximum_absolute_error": (
                    result.metrics.maximum_absolute_error
                ),

                "clipped_predictions": (
                    result.clipped_predictions
                ),

                "paired_examples": (
                    result.paired_examples
                ),

                "paired_baseline_mae": (
                    result.paired_baseline_mae
                ),

                "paired_candidate_mae": (
                    result.paired_candidate_mae
                ),

                "improvement_over_persistence_percent": (
                    result
                    .improvement_over_persistence_percent
                ),
            }
            for result in self.evaluations
        ]


class BaselineEvaluator:
    """Compare baseline algorithms on historical targets."""

    def __init__(
        self,
        forecaster: BaselineForecaster,
    ) -> None:

        self.forecaster = forecaster

    def evaluate(
        self,
        examples: Iterable[TrainingExample],
    ) -> BaselineEvaluationResult:

        grouped = defaultdict(list)

        all_predictions = []

        seen = set()

        for example in examples:

            key = (
                example.source_origin,
                example.zone_id,
                example.sensor_instance_id,
                example.forecast_origin,
                example.horizon_seconds,
            )

            if key in seen:

                raise ValueError(
                    f"Duplicate evaluation example: {key}"
                )

            seen.add(key)

            if (
                example.features.get("horizon_seconds")
                != example.horizon_seconds
            ):

                raise ValueError(
                    "Evaluation horizon metadata mismatch"
                )

            if (
                example.target_event_id
                in example.input_event_ids
            ):

                raise ValueError(
                    "Target evidence appears in model inputs"
                )

            if (
                example.registry_version
                != self.forecaster.registry.version
            ):

                raise ValueError(
                    "Evaluation registry version mismatch"
                )

            family = (
                self.forecaster.registry.get_family(
                    example.family
                )
            )

            if (
                example.canonical_unit
                != family.canonical_unit
            ):

                raise ValueError(
                    "Evaluation target unit mismatch"
                )

            group = EvaluationGroup(
                source_origin=example.source_origin,
                zone_id=example.zone_id,

                sensor_instance_id=(
                    example.sensor_instance_id
                ),

                family=example.family,

                canonical_unit=(
                    example.canonical_unit
                ),

                calibration_version=(
                    example.calibration_version
                ),

                horizon_seconds=(
                    example.horizon_seconds
                ),
            )

            # Strip the sensor feature namespace.
            # Future targets and evidence metadata
            # are not passed to the forecasting model.

            sensor_features = {
                name.removeprefix("sensor__"): value
                for name, value
                in example.features.items()
                if name.startswith("sensor__")
            }

            predictions = (
                self.forecaster.predict_all(
                    features=sensor_features,
                    family=example.family,

                    horizon_seconds=(
                        example.horizon_seconds
                    ),
                )
            )

            prediction_map = {
                prediction.model_name: prediction
                for prediction in predictions
            }

            grouped[group].append(
                (example, prediction_map)
            )

            all_predictions.extend(
                EvaluatedPrediction(
                    example=example,
                    prediction=prediction,
                )
                for prediction in predictions
            )

        evaluations = []

        for group, items in grouped.items():

            for model_name in (
                self.forecaster.config.enabled_models
            ):

                actual = [
                    example.target_value
                    for example, _ in items
                ]

                predicted = [
                    prediction_map[
                        model_name
                    ].predicted_value
                    for _, prediction_map in items
                ]

                metrics = calculate_forecast_metrics(
                    actual,
                    predicted,
                )

                paired_actual = []

                paired_baseline = []

                paired_candidate = []

                clipped_count = 0

                for example, prediction_map in items:

                    candidate = prediction_map[
                        model_name
                    ]

                    if candidate.was_clipped:

                        clipped_count += 1

                    persistence = prediction_map.get(
                        "persistence"
                    )

                    if (
                        persistence is not None
                        and persistence.is_available
                        and candidate.is_available
                    ):

                        paired_actual.append(
                            example.target_value
                        )

                        paired_baseline.append(
                            persistence.predicted_value
                        )

                        paired_candidate.append(
                            candidate.predicted_value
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

                improvement = (
                    calculate_mae_improvement(
                        baseline_metrics.mae,
                        candidate_metrics.mae,
                    )
                )

                evaluations.append(
                    BaselineEvaluation(
                        group=group,

                        model_name=model_name,

                        metrics=metrics,

                        clipped_predictions=(
                            clipped_count
                        ),

                        paired_examples=len(
                            paired_actual
                        ),

                        paired_baseline_mae=(
                            baseline_metrics.mae
                        ),

                        paired_candidate_mae=(
                            candidate_metrics.mae
                        ),

                        improvement_over_persistence_percent=(
                            improvement
                        ),
                    )
                )

        return BaselineEvaluationResult(
            evaluations=tuple(evaluations),

            predictions=tuple(all_predictions),
        )
