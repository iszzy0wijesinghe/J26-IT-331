
"""Configuration for GeoNex C3 trainable forecasting models."""

import json
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    field_validator,
)

DEFAULT_ML_CONFIG_PATH = (
    Path(__file__).resolve().parent / "ml_config.json"
)


MLModelName = Literal[
    "ridge",
    "random_forest",
    "hist_gradient_boosting",
    "residual_ridge",
    "residual_random_forest",
    "residual_hist_gradient_boosting",
]


RESIDUAL_MODEL_NAMES = frozenset({
    "residual_ridge",
    "residual_random_forest",
    "residual_hist_gradient_boosting",
})


def is_residual_model(model_name: str) -> bool:
    """Identify models that predict measurement changes."""

    return model_name in RESIDUAL_MODEL_NAMES


class MLConfig(BaseModel):
    """Validated machine learning training configuration."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    ml_version: str = Field(min_length=1)

    random_seed: int = Field(
        default=42,
        ge=0,
        le=4294967295,
    )

    enabled_models: tuple[MLModelName, ...]

    minimum_training_examples: int = Field(
        default=100,
        ge=2,
    )

    minimum_validation_examples: int = Field(
        default=30,
        ge=1,
    )

    minimum_training_origins: int = Field(
        default=30,
        ge=2,
    )

    minimum_validation_origins: int = Field(
        default=10,
        ge=1,
    )

    minimum_feature_non_null_fraction: FiniteFloat = Field(
        default=0.1,
        gt=0,
        le=1,
    )

    maximum_measurement_age_seconds: int = Field(
        default=3600,
        gt=0,
    )

    ridge_alpha: FiniteFloat = Field(
        default=1.0,
        gt=0,
    )

    random_forest_estimators: int = Field(
        default=100,
        ge=1,
    )

    random_forest_max_depth: int = Field(
        default=12,
        ge=1,
    )

    random_forest_min_samples_leaf: int = Field(
        default=3,
        ge=1,
    )

    gradient_boosting_iterations: int = Field(
        default=100,
        ge=1,
    )

    gradient_boosting_learning_rate: FiniteFloat = Field(
        default=0.05,
        gt=0,
        le=1,
    )

    gradient_boosting_max_leaf_nodes: int = Field(
        default=15,
        ge=2,
    )

    gradient_boosting_min_samples_leaf: int = Field(
        default=10,
        ge=1,
    )

    clip_to_family_bounds: bool = True

    minimum_validation_coverage: FiniteFloat = Field(
        default=0.9,
        gt=0,
        le=1,
    )

    minimum_improvement_percent: FiniteFloat = Field(
        default=5.0,
        ge=0,
        le=100,
    )

    @field_validator("enabled_models")
    @classmethod
    def validate_models(
        cls,
        models: tuple[MLModelName, ...],
    ) -> tuple[MLModelName, ...]:

        if not models:
            raise ValueError(
                "At least one ML model is required"
            )

        if len(models) != len(set(models)):
            raise ValueError(
                "Duplicate ML model names"
            )

        return models


def load_ml_config(
    path: str | Path | None = None,
) -> MLConfig:
    """Load ML training configuration."""

    config_path = (
        Path(path)
        if path is not None
        else DEFAULT_ML_CONFIG_PATH
    )

    with config_path.open(
        "r",
        encoding="utf-8",
    ) as file:
        return MLConfig.model_validate(
            json.load(file)
        )
