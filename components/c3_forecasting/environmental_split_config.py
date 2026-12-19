"""Configuration for chronological environmental dataset splitting."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).with_name("environmental_split_config.json")


@dataclass(frozen=True, slots=True)
class EnvironmentalSplitConfig:
    """Validated environmental research split configuration."""

    split_version: str = "environmental-split-1.0.0"

    training_percent: int = 60
    validation_percent: int = 20
    test_percent: int = 20

    purge_boundary_targets: bool = True
    purge_late_availability: bool = True

    minimum_origins_per_partition: int = 20

    def __post_init__(self) -> None:
        if not isinstance(self.split_version, str) or not self.split_version.strip():
            raise ValueError("Split version is required")

        percentages = (
            self.training_percent,
            self.validation_percent,
            self.test_percent,
        )

        for percentage in percentages:
            if type(percentage) is not int:
                raise ValueError("Split percentages must be integers")

            if not 1 <= percentage <= 98:
                raise ValueError("Each split percentage must be between 1 and 98")

        if sum(percentages) != 100:
            raise ValueError("Split percentages must total 100")

        if self.purge_boundary_targets is not True:
            raise ValueError("Boundary target purging cannot be disabled")

        if self.purge_late_availability is not True:
            raise ValueError("Late target availability purging cannot be disabled")

        if (
            type(self.minimum_origins_per_partition) is not int
            or self.minimum_origins_per_partition < 1
        ):
            raise ValueError("Minimum origins must be a positive integer")

    def model_dump(self) -> dict:
        """Return a serializable configuration dictionary."""

        return asdict(self)

    def model_dump_json(
        self,
        *,
        indent: int = 4,
    ) -> str:
        """Return the configuration as JSON."""

        return json.dumps(
            self.model_dump(),
            indent=indent,
        )


def load_environmental_split_config(
    path: str | Path | None = None,
) -> EnvironmentalSplitConfig:
    """Load and validate environmental split configuration."""

    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH

    if not config_path.is_file():
        raise FileNotFoundError(config_path)

    data = json.loads(config_path.read_text(encoding="utf-8-sig"))

    if not isinstance(data, dict):
        raise ValueError("Split configuration must be a JSON object")

    try:
        return EnvironmentalSplitConfig(**data)
    except TypeError as error:
        raise ValueError("Invalid environmental split configuration") from error
