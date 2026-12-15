
"""Configuration for GeoNex C3 cross-sensor features."""

import json
import re
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)


DEFAULT_CROSS_SENSOR_CONFIG_PATH = (
    Path(__file__).resolve().parent
    / "cross_sensor_config.json"
)


class CrossSensorConfig(BaseModel):
    """Validated cross-sensor feature configuration."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    cross_sensor_version: str = Field(
        min_length=1
    )

    maximum_latest_age_seconds: int = Field(
        default=3600,
        gt=0,
    )

    maximum_pair_time_difference_seconds: int = Field(
        default=900,
        ge=0,
    )

    minimum_eligible_sensors_per_family: int = Field(
        default=1,
        ge=1,
    )

    include_backup_sensors: bool = False

    include_family_statistics: bool = True

    include_pair_features: bool = True

    family_pairs: tuple[
        tuple[str, str],
        ...,
    ]

    @field_validator("family_pairs")
    @classmethod
    def validate_family_pairs(
        cls,
        pairs: tuple[tuple[str, str], ...],
    ) -> tuple[tuple[str, str], ...]:

        seen = set()

        for left, right in pairs:

            for family in (left, right):

                if not re.fullmatch(
                    r"[a-z][a-z0-9_]*",
                    family,
                ):

                    raise ValueError(
                        f"Invalid family name: {family}"
                    )

            if left == right:

                raise ValueError(
                    "A family cannot be paired with itself"
                )

            key = tuple(
                sorted((left, right))
            )

            if key in seen:

                raise ValueError(
                    f"Duplicate family pair: {key}"
                )

            seen.add(key)

        return pairs


def load_cross_sensor_config(
    path: str | Path | None = None,
) -> CrossSensorConfig:
    """Load cross-sensor configuration."""

    config_path = (
        Path(path)
        if path is not None
        else DEFAULT_CROSS_SENSOR_CONFIG_PATH
    )

    if not config_path.is_file():

        raise FileNotFoundError(
            f"Cross-sensor configuration not found: "
            f"{config_path}"
        )

    with config_path.open(
        "r",
        encoding="utf-8",
    ) as file:

        data = json.load(file)

    return CrossSensorConfig.model_validate(
        data
    )
