
"""Configuration for GeoNex C3 baseline forecasting."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


DEFAULT_BASELINE_CONFIG_PATH = (
    Path(__file__).resolve().parent
    / "baseline_config.json"
)

BaselineName = Literal[
    "persistence",
    "linear_trend",
    "rolling_mean",
]


class BaselineConfig(BaseModel):
    """Validated baseline forecasting configuration."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    baseline_version: str = Field(min_length=1)

    enabled_models: tuple[BaselineName, ...]

    rolling_mean_window_seconds: int = Field(
        default=3600,
        gt=0,
    )

    maximum_measurement_age_seconds: int = Field(
        default=3600,
        gt=0,
    )

    maximum_trend_horizon_seconds: int = Field(
        default=21600,
        gt=0,
    )

    minimum_trend_points: int = Field(
        default=2,
        ge=2,
    )

    clip_to_family_bounds: bool = True

    @field_validator("enabled_models")
    @classmethod
    def validate_models(
        cls,
        models: tuple[BaselineName, ...],
    ) -> tuple[BaselineName, ...]:

        if not models:
            raise ValueError(
                "At least one baseline model is required"
            )

        if len(set(models)) != len(models):
            raise ValueError(
                "Duplicate baseline model names"
            )

        return models


def load_baseline_config(
    path: str | Path | None = None,
) -> BaselineConfig:
    """Load baseline forecasting configuration."""

    config_path = (
        Path(path)
        if path is not None
        else DEFAULT_BASELINE_CONFIG_PATH
    )

    if not config_path.is_file():
        raise FileNotFoundError(
            f"Baseline configuration not found: {config_path}"
        )

    with config_path.open(
        "r",
        encoding="utf-8",
    ) as file:

        data = json.load(file)

    return BaselineConfig.model_validate(data)
