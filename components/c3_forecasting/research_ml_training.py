"""Retrospective ML training and validation for GeoNex C3."""

from collections import defaultdict
from dataclasses import dataclass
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
from components.c3_forecasting.research_ml_adapter import (
    ResearchMLInput,
)
from components.c3_forecasting.research_splitter import (
    ResearchDatasetSplit,
    validate_research_split,
)


@dataclass(frozen=True, slots=True)
class ResearchCandidateResult:
    model: FittedMLModel
    metrics: ForecastMetrics
    common_target_count: int
    common_target_coverage: float
    common_candidate_mae: float | None
    common_persistence_mae: float | None
    improvement_percent: float | None
    mean_absolute_alignment_error_seconds: float | None
    eligible_for_selection: bool
    rejection_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ResearchGroupResult:
    group: MLTrainingGroup
    candidates: tuple[ResearchCandidateResult, ...]
    selected_candidate: ResearchCandidateResult | None
    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ResearchMLTrainingResult:
    groups: tuple[ResearchGroupResult, ...]
    assessment_context: str = "RETROSPECTIVE"
    production_approval: bool = False

    @property
    def trained_models(self) -> int:
        return sum(len(group.candidates) for group in self.groups)

    @property
    def selected_models(self) -> int:
        return sum(group.selected_candidate is not None for group in self.groups)

    def summary(self) -> dict:
        return {
            "assessment_context": (self.assessment_context),
            "trained_models": self.trained_models,
            "selected_models": self.selected_models,
            "production_approval": False,
            "groups": [
                {
                    "zone_id": result.group.zone_id,
                    "sensor_instance_id": (result.group.sensor_instance_id),
                    "family": result.group.family,
                    "unit": result.group.canonical_unit,
                    "horizon_seconds": (result.group.horizon_seconds),
                    "research_model_identity": (result.group.dataset_version),
                    "selected_candidate": (
                        result.selected_candidate.model.model_name
                        if result.selected_candidate is not None
                        else None
                    ),
                    "issues": list(result.issues),
                    "candidates": [
                        {
                            "model": candidate.model.model_name,
                            "training_examples": (candidate.model.training_examples),
                            "feature_count": len(candidate.model.feature_columns),
                            "validation_examples": (candidate.metrics.total_examples),
                            "coverage": (candidate.metrics.coverage),
                            "mae": candidate.metrics.mae,
                            "rmse": candidate.metrics.rmse,
                            "bias": candidate.metrics.bias,
                            "common_target_count": (candidate.common_target_count),
                            "common_target_coverage": (candidate.common_target_coverage),
                            "common_candidate_mae": (candidate.common_candidate_mae),
                            "common_persistence_mae": (candidate.common_persistence_mae),
                            "improvement_percent": (candidate.improvement_percent),
                            "mean_absolute_alignment_error_seconds": (
                                candidate.mean_absolute_alignment_error_seconds
                            ),
                            "eligible_for_selection": (candidate.eligible_for_selection),
                            "rejection_reasons": list(candidate.rejection_reasons),
                        }
                        for candidate in result.candidates
                    ],
                }
                for result in self.groups
            ],
        }


class ResearchMLTrainingManager:
    """Train retrospective candidates without test-set tuning."""

    def __init__(
        self,
        forecaster: MLForecaster,
        baseline: BaselineForecaster,
    ) -> None:
        self.forecaster = forecaster
        self.baseline = baseline

        if "persistence" not in baseline.config.enabled_models:
            raise ValueError("Persistence baseline required")

        if configuration_digest(forecaster.registry.config) != configuration_digest(
            baseline.registry.config
        ):
            raise ValueError("Forecasting registry mismatch")

    def _train_group(
        self,
        group: MLTrainingGroup,
        training: list[ResearchMLInput],
        validation: list[ResearchMLInput],
    ) -> ResearchGroupResult:

        config = self.forecaster.config

        validation_origins = {item.forecast_origin for item in validation}

        training_targets = {item.target_event_id for item in training}

        validation_targets = {item.target_event_id for item in validation}

        if len(training_targets) < config.minimum_training_examples:
            return ResearchGroupResult(
                group,
                (),
                None,
                ("insufficient_unique_training_targets",),
            )

        if (
            len(validation) < config.minimum_validation_examples
            or len(validation_origins) < config.minimum_validation_origins
            or len(validation_targets) < config.minimum_validation_examples
        ):
            return ResearchGroupResult(
                group,
                (),
                None,
                ("insufficient_validation_data",),
            )

        if training_targets & validation_targets:
            raise ValueError("Training and validation targets overlap")

        models = []
        issues = []

        for name in config.enabled_models:
            try:
                fitted = self.forecaster.fit(
                    name,
                    training,
                )

                models.append(fitted)

            except ValueError as error:
                issues.append(f"{name}: {error}")

        if not models:
            return ResearchGroupResult(
                group,
                (),
                None,
                tuple(issues),
            )

        actual = [item.target_value for item in validation]

        baseline_values = []

        for item in validation:
            sensor_features = {
                name.removeprefix("sensor__"): value
                for name, value in item.features.items()
                if name.startswith("sensor__")
            }

            prediction = self.baseline.predict(
                "persistence",
                features=sensor_features,
                family=item.family,
                horizon_seconds=item.horizon_seconds,
            )

            baseline_values.append(prediction.predicted_value)

        predictions = {}

        for model in models:
            predictions[model.model_name] = [
                self.forecaster.predict(
                    model,
                    features=item.features,
                    group=item.group,
                ).predicted_value
                for item in validation
            ]

        # All successfully fitted candidates are
        # compared using the same validation rows.

        common_indices = [
            index
            for index in range(len(validation))
            if baseline_values[index] is not None
            and all(predictions[model.model_name][index] is not None for model in models)
        ]

        common_actual = [actual[index] for index in common_indices]

        common_baseline = [baseline_values[index] for index in common_indices]

        baseline_metrics = calculate_forecast_metrics(
            common_actual,
            common_baseline,
        )

        common_coverage = len(common_indices) / len(validation)

        common_unique_targets = len({validation[index].target_event_id for index in common_indices})

        mean_alignment_error = (
            fmean(
                abs(validation[index].research_example.alignment_error_seconds)
                for index in common_indices
            )
            if common_indices
            else None
        )

        candidates = []

        for model in models:
            values = predictions[model.model_name]

            metrics = calculate_forecast_metrics(
                actual,
                values,
            )

            common_metrics = calculate_forecast_metrics(
                common_actual,
                [values[index] for index in common_indices],
            )

            improvement = calculate_mae_improvement(
                baseline_metrics.mae,
                common_metrics.mae,
            )

            reasons = []

            if metrics.coverage is None or metrics.coverage < config.minimum_validation_coverage:
                reasons.append("insufficient_prediction_coverage")

            if common_coverage < config.minimum_validation_coverage:
                reasons.append("insufficient_common_coverage")

            if common_unique_targets < config.minimum_validation_examples:
                reasons.append("insufficient_unique_common_targets")

            if improvement is None or improvement < config.minimum_improvement_percent:
                reasons.append("insufficient_improvement_over_persistence")

            candidates.append(
                ResearchCandidateResult(
                    model=model,
                    metrics=metrics,
                    common_target_count=len(common_indices),
                    common_target_coverage=(common_coverage),
                    common_candidate_mae=(common_metrics.mae),
                    common_persistence_mae=(baseline_metrics.mae),
                    improvement_percent=improvement,
                    mean_absolute_alignment_error_seconds=(mean_alignment_error),
                    eligible_for_selection=not reasons,
                    rejection_reasons=tuple(reasons),
                )
            )

        selectable = [
            candidate
            for candidate in candidates
            if candidate.eligible_for_selection and candidate.common_candidate_mae is not None
        ]

        selected = (
            min(
                selectable,
                key=lambda candidate: (
                    candidate.common_candidate_mae,
                    -candidate.metrics.coverage,
                    candidate.model.model_name,
                ),
            )
            if selectable
            else None
        )

        return ResearchGroupResult(
            group=group,
            candidates=tuple(candidates),
            selected_candidate=selected,
            issues=tuple(issues),
        )

    def train(
        self,
        split: ResearchDatasetSplit,
    ) -> ResearchMLTrainingResult:

        validate_research_split(split)

        if configuration_digest(self.forecaster.registry.config) != split.dataset.registry_sha256:
            raise ValueError("Research registry snapshot mismatch")

        training_groups = defaultdict(list)
        validation_groups = defaultdict(list)

        for example in split.train.examples:
            item = ResearchMLInput(example)

            training_groups[item.group].append(item)

        for example in split.validation.examples:
            item = ResearchMLInput(example)

            validation_groups[item.group].append(item)

        results = []

        for group, training in training_groups.items():
            validation = validation_groups.get(
                group,
                [],
            )

            results.append(
                self._train_group(
                    group,
                    training,
                    validation,
                )
            )

        return ResearchMLTrainingResult(
            groups=tuple(results),
            production_approval=False,
        )
