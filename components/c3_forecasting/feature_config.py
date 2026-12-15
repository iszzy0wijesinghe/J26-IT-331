
"""Configuration for GeoNex C3 environmental features."""

import json
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)


DEFAULT_FEATURE_CONFIG_PATH = (
    Path(__file__).resolve().parent
    / "feature_config.json"
)


class FeatureConfig(BaseModel):
    """Validated environmental feature configuration."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    feature_version: str = Field(
        min_length=1
    )

    timezone: str = "Asia/Colombo"

    rolling_windows_seconds: tuple[int, ...]

    minimum_points_for_statistics: int = Field(
        default=2,
        ge=2,
    )

    minimum_points_for_trend: int = Field(
        default=3,
        ge=2,
    )

    include_temporal_features: bool = True

    include_quality_features: bool = True

    include_trend_features: bool = True

    include_rolling_features: bool = True

    @field_validator("timezone")
    @classmethod
    def validate_timezone(
        cls,
        value: str,
    ) -> str:

        try:
            ZoneInfo(value)

        except ZoneInfoNotFoundError as error:

            raise ValueError(
                f"Unknown timezone: {value}"
            ) from error

        return value

    @field_validator("rolling_windows_seconds")
    @classmethod
    def validate_windows(
        cls,
        windows: tuple[int, ...],
    ) -> tuple[int, ...]:

        if not windows:

            raise ValueError(
                "At least one rolling window is required"
            )

        if any(window <= 0 for window in windows):

            raise ValueError(
                "Rolling windows must be positive"
            )

        if len(windows) != len(set(windows)):

            raise ValueError(
                "Duplicate rolling windows are not allowed"
            )

        return tuple(sorted(windows))


def load_feature_config(
    path: str | Path | None = None,
) -> FeatureConfig:
    """Load the feature engineering configuration."""

    config_path = (
        Path(path)
        if path is not None
        else DEFAULT_FEATURE_CONFIG_PATH
    )

    if not config_path.is_file():

        raise FileNotFoundError(
            f"Feature configuration not found: "
            f"{config_path}"
        )

    with config_path.open(
        "r",
        encoding="utf-8",
    ) as file:

        data = json.load(file)

    return FeatureConfig.model_validate(data)
