"""Configuration for retrospective C3 historical replay."""

import json
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

DEFAULT_REPLAY_CONFIG_PATH = Path(__file__).resolve().parent / "replay_config.json"


class ReplayConfig(BaseModel):
    """Explicit retrospective research policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    replay_version: str = Field(min_length=1)

    availability_policy: Literal["ASSUMED_FIXED_DELAY"] = "ASSUMED_FIXED_DELAY"

    assumed_availability_delay_seconds: int = Field(
        default=0,
        ge=0,
    )

    lookback_seconds: int = Field(
        default=604800,
        gt=0,
    )

    origin_stride_seconds: int = Field(
        default=900,
        gt=0,
    )

    candidate_horizons_seconds: tuple[int, ...]

    target_alignment_policy: Literal[
        "EXACT",
        "NEAREST",
        "FORWARD",
    ] = "NEAREST"

    target_tolerance_seconds: int = Field(
        default=120,
        ge=0,
    )

    minimum_eligible_history_points: int = Field(
        default=3,
        ge=1,
    )

    maximum_origins: int = Field(
        default=10000,
        gt=0,
    )

    @field_validator("candidate_horizons_seconds")
    @classmethod
    def validate_horizons(
        cls,
        horizons: tuple[int, ...],
    ) -> tuple[int, ...]:

        if not horizons:
            raise ValueError("At least one horizon is required")

        if any(horizon <= 0 for horizon in horizons):
            raise ValueError("Prediction horizons must be positive")

        if len(horizons) != len(set(horizons)):
            raise ValueError("Duplicate prediction horizons")

        return tuple(sorted(horizons))

    @model_validator(mode="after")
    def validate_alignment(self):

        if self.target_alignment_policy == "EXACT":
            if self.target_tolerance_seconds != 0:
                raise ValueError("Exact alignment requires zero tolerance")

        elif self.target_tolerance_seconds >= min(self.candidate_horizons_seconds):
            raise ValueError(
                "Target tolerance must be shorter than the smallest prediction horizon"
            )

        return self


def load_replay_config(
    path: str | Path | None = None,
) -> ReplayConfig:
    """Load retrospective replay configuration."""

    config_path = Path(path) if path is not None else DEFAULT_REPLAY_CONFIG_PATH

    with config_path.open(
        "r",
        encoding="utf-8",
    ) as file:
        return ReplayConfig.model_validate(json.load(file))
