"""Configuration for chronological GeoNex C3 dataset splitting."""

import json
import math
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    model_validator,
)

DEFAULT_SPLIT_CONFIG_PATH = Path(__file__).resolve().parent / "dataset_split_config.json"


class DatasetSplitConfig(BaseModel):
    """Validated chronological splitting policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    split_version: str = Field(min_length=1)

    train_fraction: FiniteFloat = Field(
        default=0.70,
        gt=0,
        lt=1,
    )

    validation_fraction: FiniteFloat = Field(
        default=0.15,
        gt=0,
        lt=1,
    )

    test_fraction: FiniteFloat = Field(
        default=0.15,
        gt=0,
        lt=1,
    )

    embargo_seconds: int = Field(
        default=0,
        ge=0,
    )

    minimum_examples_per_split: int = Field(
        default=1,
        ge=1,
    )

    purge_cross_boundary_targets: bool = True

    @model_validator(mode="after")
    def validate_fractions(self):

        total = self.train_fraction + self.validation_fraction + self.test_fraction

        if not math.isclose(
            total,
            1.0,
            rel_tol=0.0,
            abs_tol=1e-9,
        ):
            raise ValueError("Dataset split fractions must sum to 1")

        if not self.purge_cross_boundary_targets:
            raise ValueError("Cross-boundary target purging must remain enabled")

        return self


def load_dataset_split_config(
    path: str | Path | None = None,
) -> DatasetSplitConfig:
    """Load the chronological dataset splitting policy."""

    config_path = Path(path) if path is not None else DEFAULT_SPLIT_CONFIG_PATH

    if not config_path.is_file():
        raise FileNotFoundError(f"Dataset split configuration not found: {config_path}")

    with config_path.open(
        "r",
        encoding="utf-8",
    ) as file:
        data = json.load(file)

    return DatasetSplitConfig.model_validate(data)
