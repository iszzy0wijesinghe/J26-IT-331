
"""Trainable sensor forecasting models for GeoNex C3."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import sklearn
from sklearn.ensemble import (
    HistGradientBoostingRegressor,
    RandomForestRegressor,
)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from components.c3_forecasting.baseline_forecasting import (
    ForecastStatus,
    finite_feature,
)
from components.c3_forecasting.dataset_builder import (
    TrainingExample,
)
from components.c3_forecasting.feature_engineering import (
    FeatureValue,
)
from components.c3_forecasting.ml_config import (
    MLConfig,
    MLModelName,
    is_residual_model,
    load_ml_config,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)
from shared.enums import SourceOrigin


@dataclass(frozen=True, slots=True)
class MLTrainingGroup:
    """Identity of a compatible forecasting model."""

    source_origin: SourceOrigin
    zone_id: str
    sensor_instance_id: str
    family: str
    canonical_unit: str
    horizon_seconds: int
    dataset_version: str
    feature_version: str
    registry_version: str
    calibration_version: str
    cross_sensor_version: str | None

    @classmethod
    def from_example(
        cls,
        example: TrainingExample,
    ) -> "MLTrainingGroup":

        return cls(
            source_origin=example.source_origin,
            zone_id=example.zone_id,
            sensor_instance_id=example.sensor_instance_id,
            family=example.family,
            canonical_unit=example.canonical_unit,
            horizon_seconds=example.horizon_seconds,
            dataset_version=example.dataset_version,
            feature_version=example.feature_version,
            registry_version=example.registry_version,
            calibration_version=example.calibration_version,
            cross_sensor_version=example.cross_sensor_version,
        )


@dataclass(frozen=True, slots=True)
class MLPrediction:
    """One trainable-model prediction."""

    model_name: str
    model_version: str

    group: MLTrainingGroup

    status: ForecastStatus

    predicted_value: float | None
    raw_predicted_value: float | None

    was_clipped: bool

    reason: str | None = None

    @property
    def is_available(self) -> bool:

        return (
            self.status == ForecastStatus.AVAILABLE
            and self.predicted_value is not None
        )


@dataclass(frozen=True, slots=True)
class FittedMLModel:
    """Fitted forecasting model and its input schema."""

    model_name: MLModelName
    model_version: str

    group: MLTrainingGroup

    feature_columns: tuple[str, ...]

    training_examples: int
    training_origins: int

    sklearn_version: str
    numpy_version: str

    minimum: float | None
    maximum: float | None

    config: MLConfig

    estimator: Pipeline


def allowed_feature_name(name: str) -> bool:
    """Prevent arbitrary metadata entering the model."""

    return name == "horizon_seconds" or name.startswith(
        (
            "sensor__",
            "context__",
            "reporting__",
        )
    )


def select_feature_columns(
    examples: Sequence[TrainingExample],
    minimum_non_null_fraction: float,
) -> tuple[str, ...]:
    """Select usable features using training data only."""

    if not examples:
        raise ValueError(
            "Cannot select features from an empty dataset"
        )

    all_names = set()

    for example in examples:
        all_names.update(example.features)

    columns = []

    for name in sorted(all_names):

        if not allowed_feature_name(name):
            raise ValueError(
                f"Unexpected ML input feature: {name}"
            )

        valid_values = [
            finite_feature(
                example.features.get(name)
            )
            for example in examples
        ]

        valid_count = sum(
            value is not None
            for value in valid_values
        )

        fraction = valid_count / len(examples)

        if fraction >= minimum_non_null_fraction:
            columns.append(name)

    if not columns:
        raise ValueError("No usable training features")

    return tuple(columns)


def build_feature_matrix(
    feature_rows: Sequence[Mapping[str, FeatureValue]],
    feature_columns: tuple[str, ...],
) -> np.ndarray:
    """Build an ordered numerical matrix."""

    matrix = []

    for features in feature_rows:

        row = []

        for column in feature_columns:

            value = finite_feature(
                features.get(column)
            )

            row.append(
                np.nan if value is None else value
            )

        matrix.append(row)

    return np.asarray(
        matrix,
        dtype=np.float64,
    ).reshape(
        len(feature_rows),
        len(feature_columns),
    )


def quality_status(
    features: Mapping[str, FeatureValue],
    maximum_age_seconds: int,
) -> ForecastStatus:
    """Apply minimum evidence quality requirements."""

    latest = finite_feature(
        features.get("sensor__latest_value")
    )

    age = finite_feature(
        features.get(
            "sensor__latest_value_age_seconds"
        )
    )

    if latest is None or age is None:
        return ForecastStatus.INSUFFICIENT_DATA

    if age < 0:
        return ForecastStatus.INVALID_INPUT

    if age > maximum_age_seconds:
        return ForecastStatus.STALE_DATA

    if (
        features.get(
            "sensor__latest_evidence_missing"
        )
        != 0
    ):
        return ForecastStatus.INSUFFICIENT_DATA

    return ForecastStatus.AVAILABLE


def build_training_targets(
    model_name: MLModelName,
    examples: Sequence[TrainingExample],
) -> np.ndarray:
    """Create absolute or residual supervised targets."""

    targets = []

    residual = is_residual_model(model_name)

    for example in examples:

        target = float(example.target_value)

        if not math.isfinite(target):
            raise ValueError(
                "Non-finite training target"
            )

        if residual:

            latest = finite_feature(
                example.features.get(
                    "sensor__latest_value"
                )
            )

            if latest is None:
                raise ValueError(
                    "Residual target requires a latest value"
                )

            target -= latest

        if not math.isfinite(target):
            raise ValueError(
                "Non-finite transformed training target"
            )

        targets.append(target)

    return np.asarray(
        targets,
        dtype=np.float64,
    )


def reconstruct_prediction(
    model_name: MLModelName,
    prediction: float,
    latest_value: float,
) -> float:
    """Convert the estimator output into a physical value."""

    if is_residual_model(model_name):
        return latest_value + prediction

    return prediction


class MLForecaster:
    """Train and execute compatible ML forecasting models."""

    def __init__(
        self,
        registry: SensorRegistry,
        config: MLConfig | None = None,
    ) -> None:

        self.registry = registry

        self.config = (
            config
            if config is not None
            else load_ml_config()
        )

    def _create_estimator(
        self,
        model_name: MLModelName,
    ) -> Pipeline:

        estimator_name = (
            model_name.removeprefix("residual_")
            if is_residual_model(model_name)
            else model_name
        )

        if estimator_name == "ridge":

            return Pipeline(
                [
                    (
                        "imputer",
                        SimpleImputer(
                            strategy="median",
                            add_indicator=True,
                        ),
                    ),
                    (
                        "scaler",
                        StandardScaler(),
                    ),
                    (
                        "model",
                        Ridge(
                            alpha=self.config.ridge_alpha,
                        ),
                    ),
                ]
            )

        if estimator_name == "random_forest":

            return Pipeline(
                [
                    (
                        "imputer",
                        SimpleImputer(
                            strategy="median",
                            add_indicator=True,
                        ),
                    ),
                    (
                        "model",
                        RandomForestRegressor(
                            n_estimators=(
                                self.config
                                .random_forest_estimators
                            ),
                            max_depth=(
                                self.config
                                .random_forest_max_depth
                            ),
                            min_samples_leaf=(
                                self.config
                                .random_forest_min_samples_leaf
                            ),
                            random_state=(
                                self.config.random_seed
                            ),
                            n_jobs=1,
                        ),
                    ),
                ]
            )

        if estimator_name == "hist_gradient_boosting":

            return Pipeline(
                [
                    (
                        "model",
                        HistGradientBoostingRegressor(
                            max_iter=(
                                self.config
                                .gradient_boosting_iterations
                            ),
                            learning_rate=(
                                self.config
                                .gradient_boosting_learning_rate
                            ),
                            max_leaf_nodes=(
                                self.config
                                .gradient_boosting_max_leaf_nodes
                            ),
                            min_samples_leaf=(
                                self.config
                                .gradient_boosting_min_samples_leaf
                            ),
                            random_state=(
                                self.config.random_seed
                            ),
                            early_stopping=False,
                        ),
                    ),
                ]
            )

        raise ValueError(
            f"Unknown ML model: {model_name}"
        )

    def fit(
        self,
        model_name: MLModelName,
        examples: Sequence[TrainingExample],
    ) -> FittedMLModel:
        """Fit one model using training examples only."""

        if model_name not in self.config.enabled_models:
            raise ValueError(
                f"ML model is not enabled: {model_name}"
            )

        if not examples:
            raise ValueError(
                "Training examples are empty"
            )

        group = MLTrainingGroup.from_example(
            examples[0]
        )

        family = self.registry.get_family(
            group.family
        )

        if group.registry_version != self.registry.version:
            raise ValueError(
                "Training registry version mismatch"
            )

        if group.canonical_unit != family.canonical_unit:
            raise ValueError(
                "Training measurement unit mismatch"
            )

        if family.measurement_kind not in {
            "instantaneous",
            "rate",
        }:
            raise ValueError(
                "Unsupported measurement kind "
                "for generic ML forecasting"
            )

        eligible = []

        seen_origins = set()

        for example in examples:

            if MLTrainingGroup.from_example(example) != group:
                raise ValueError(
                    "Mixed ML training groups"
                )

            if example.forecast_origin in seen_origins:
                raise ValueError(
                    "Duplicate training forecast origin"
                )

            seen_origins.add(
                example.forecast_origin
            )

            if example.target_event_id in example.input_event_ids:
                raise ValueError(
                    "Target evidence appears in inputs"
                )

            if (
                example.features.get("horizon_seconds")
                != group.horizon_seconds
            ):
                raise ValueError(
                    "Training horizon mismatch"
                )

            if not math.isfinite(example.target_value):
                raise ValueError(
                    "Non-finite training target"
                )

            if (
                family.minimum is not None
                and example.target_value < family.minimum
            ):
                raise ValueError(
                    "Training target below family minimum"
                )

            if (
                family.maximum is not None
                and example.target_value > family.maximum
            ):
                raise ValueError(
                    "Training target above family maximum"
                )

            status = quality_status(
                example.features,
                self.config.maximum_measurement_age_seconds,
            )

            if status != ForecastStatus.AVAILABLE:
                continue

            latest = finite_feature(
                example.features.get(
                    "sensor__latest_value"
                )
            )

            if latest is None:
                continue

            if (
                family.minimum is not None
                and latest < family.minimum
            ):
                continue

            if (
                family.maximum is not None
                and latest > family.maximum
            ):
                continue

            eligible.append(example)

        if len(eligible) < self.config.minimum_training_examples:
            raise ValueError(
                "Insufficient eligible training examples"
            )

        unique_origins = {
            example.forecast_origin
            for example in eligible
        }

        if len(unique_origins) < self.config.minimum_training_origins:
            raise ValueError(
                "Insufficient unique training origins"
            )

        feature_columns = select_feature_columns(
            eligible,
            self.config.minimum_feature_non_null_fraction,
        )

        matrix = build_feature_matrix(
            [
                example.features
                for example in eligible
            ],
            feature_columns,
        )

        targets = build_training_targets(
            model_name,
            eligible,
        )

        estimator = self._create_estimator(
            model_name
        )

        estimator.fit(
            matrix,
            targets,
        )

        return FittedMLModel(
            model_name=model_name,
            model_version=self.config.ml_version,
            group=group,
            feature_columns=feature_columns,
            training_examples=len(eligible),
            training_origins=len(unique_origins),
            sklearn_version=sklearn.__version__,
            numpy_version=np.__version__,
            minimum=family.minimum,
            maximum=family.maximum,
            config=self.config,
            estimator=estimator,
        )

    def predict(
        self,
        model: FittedMLModel,
        *,
        features: Mapping[str, FeatureValue],
        group: MLTrainingGroup,
    ) -> MLPrediction:
        """Predict without accessing future targets."""

        def unavailable(
            status: ForecastStatus,
            reason: str,
        ) -> MLPrediction:

            return MLPrediction(
                model_name=model.model_name,
                model_version=model.model_version,
                group=group,
                status=status,
                predicted_value=None,
                raw_predicted_value=None,
                was_clipped=False,
                reason=reason,
            )

        if group != model.group:
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Prediction group does not match fitted model",
            )

        if group.registry_version != self.registry.version:
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Active registry version mismatch",
            )

        if (
            features.get("horizon_seconds")
            != group.horizon_seconds
        ):
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Prediction horizon mismatch",
            )

        status = quality_status(
            features,
            model.config.maximum_measurement_age_seconds,
        )

        if status != ForecastStatus.AVAILABLE:
            return unavailable(
                status,
                "Evidence quality requirements not met",
            )

        latest = finite_feature(
            features.get(
                "sensor__latest_value"
            )
        )

        if latest is None:
            return unavailable(
                ForecastStatus.INSUFFICIENT_DATA,
                "Latest measurement is unavailable",
            )

        if (
            model.minimum is not None
            and latest < model.minimum
        ):
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Latest value below family minimum",
            )

        if (
            model.maximum is not None
            and latest > model.maximum
        ):
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Latest value above family maximum",
            )

        matrix = build_feature_matrix(
            [features],
            model.feature_columns,
        )

        estimator_output = float(
            model.estimator.predict(matrix)[0]
        )

        if not math.isfinite(estimator_output):
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Non-finite ML prediction",
            )

        prediction = reconstruct_prediction(
            model.model_name,
            estimator_output,
            latest,
        )

        if not math.isfinite(prediction):
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Non-finite reconstructed prediction",
            )

        raw_prediction = prediction

        if model.config.clip_to_family_bounds:

            if model.minimum is not None:
                prediction = max(
                    model.minimum,
                    prediction,
                )

            if model.maximum is not None:
                prediction = min(
                    model.maximum,
                    prediction,
                )

        elif (
            model.minimum is not None
            and prediction < model.minimum
        ) or (
            model.maximum is not None
            and prediction > model.maximum
        ):
            return unavailable(
                ForecastStatus.INVALID_INPUT,
                "Prediction outside family bounds",
            )

        return MLPrediction(
            model_name=model.model_name,
            model_version=model.model_version,
            group=group,
            status=ForecastStatus.AVAILABLE,
            predicted_value=prediction,
            raw_predicted_value=raw_prediction,
            was_clipped=(
                prediction != raw_prediction
            ),
        )
