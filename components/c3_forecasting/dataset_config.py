"""Configuration for GeoNex C3 training datasets."""

import json
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

DEFAULT_DATASET_CONFIG_PATH = Path(__file__).resolve().parent / "dataset_config.json"


class DatasetConfig(BaseModel):
    """Validated configuration for supervised datasets."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    dataset_version: str = Field(min_length=1)

    lookback_seconds: int = Field(
        default=604800,
        gt=0,
    )

    origin_stride_seconds: int = Field(
        default=900,
        gt=0,
    )

    candidate_horizons_seconds: tuple[int, ...]

    minimum_eligible_history_points: int = Field(
        default=3,
        ge=1,
    )

    maximum_origins: int = Field(
        default=10000,
        gt=0,
    )

    maximum_examples: int = Field(
        default=100000,
        gt=0,
    )

    include_zone_features: bool = True

    include_missingness_features: bool = True

    include_backup_targets: bool = False

    @field_validator("candidate_horizons_seconds")
    @classmethod
    def validate_horizons(
        cls,
        horizons: tuple[int, ...],
    ) -> tuple[int, ...]:

        if not horizons:
            raise ValueError("At least one candidate horizon is required")

        if any(horizon <= 0 for horizon in horizons):
            raise ValueError("Candidate horizons must be positive")

        if len(set(horizons)) != len(horizons):
            raise ValueError("Duplicate candidate horizons")

        return tuple(sorted(horizons))


def load_dataset_config(
    path: str | Path | None = None,
) -> DatasetConfig:
    """Load dataset generation configuration."""

    config_path = Path(path) if path is not None else DEFAULT_DATASET_CONFIG_PATH

    if not config_path.is_file():
        raise FileNotFoundError(f"Dataset configuration not found: {config_path}")

    with config_path.open(
        "r",
        encoding="utf-8",
    ) as file:
        data = json.load(file)

    return DatasetConfig.model_validate(data)
