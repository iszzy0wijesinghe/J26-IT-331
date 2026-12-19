"""Configuration for multivariate environmental ML experiments."""

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).with_name("environmental_ml_config.json")

SUPPORTED_MODELS = (
    "ridge",
    "random_forest",
    "hist_gradient_boosting",
    "residual_ridge",
    "residual_random_forest",
    "residual_hist_gradient_boosting",
)


@dataclass(frozen=True, slots=True)
class EnvironmentalMLConfig:
    """Research-only environmental forecasting configuration."""

    ml_version: str = "environmental-ml-1.0.0"

    random_state: int = 42

    candidate_models: tuple[str, ...] = SUPPORTED_MODELS

    maximum_selected_features: int = 128

    minimum_training_examples: int = 100
    minimum_validation_examples: int = 20

    minimum_validation_coverage: float = 0.90
    minimum_common_coverage: float = 0.90
    minimum_improvement_percent: float = 1.0

    ridge_alpha: float = 10.0

    random_forest_estimators: int = 60
    random_forest_max_depth: int = 8
    random_forest_min_samples_leaf: int = 5
    random_forest_max_features: float = 0.5
    random_forest_jobs: int = 2

    gradient_boosting_iterations: int = 100
    gradient_boosting_learning_rate: float = 0.05
    gradient_boosting_max_leaf_nodes: int = 15
    gradient_boosting_min_samples_leaf: int = 20

    def __post_init__(self) -> None:

        if not isinstance(self.ml_version, str) or not self.ml_version.strip():
            raise ValueError("ML version is required")

        if type(self.random_state) is not int or not 0 <= self.random_state <= 2**32 - 1:
            raise ValueError("Random state must be a valid unsigned 32-bit integer")

        if not isinstance(
            self.candidate_models,
            (tuple, list),
        ):
            raise ValueError("Candidate models must be a sequence")

        models = tuple(self.candidate_models)

        if not models:
            raise ValueError("At least one model is required")

        for model in models:
            if not isinstance(model, str):
                raise ValueError("Invalid candidate model identity")

            if model not in SUPPORTED_MODELS:
                raise ValueError(f"Unsupported candidate model: {model}")

        if len(set(models)) != len(models):
            raise ValueError("Duplicate candidate models")

        object.__setattr__(
            self,
            "candidate_models",
            models,
        )

        positive_integer_fields = (
            "maximum_selected_features",
            "minimum_training_examples",
            "minimum_validation_examples",
            "random_forest_estimators",
            "random_forest_max_depth",
            "random_forest_min_samples_leaf",
            "random_forest_jobs",
            "gradient_boosting_iterations",
            "gradient_boosting_max_leaf_nodes",
            "gradient_boosting_min_samples_leaf",
        )

        for name in positive_integer_fields:
            value = getattr(self, name)

            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")

        if self.gradient_boosting_max_leaf_nodes < 2:
            raise ValueError("Gradient boosting requires at least two leaf nodes")

        if self.minimum_training_examples < 2:
            raise ValueError("At least two training examples are required")

        ratio_fields = (
            "minimum_validation_coverage",
            "minimum_common_coverage",
            "random_forest_max_features",
        )

        for name in ratio_fields:
            value = getattr(self, name)

            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0.0 < value <= 1.0
            ):
                raise ValueError(f"{name} must be between 0 and 1")

        if (
            isinstance(self.minimum_improvement_percent, bool)
            or not isinstance(
                self.minimum_improvement_percent,
                (int, float),
            )
            or not math.isfinite(self.minimum_improvement_percent)
            or not 0.0 <= self.minimum_improvement_percent <= 100.0
        ):
            raise ValueError("Minimum improvement must be between 0 and 100")

        for name in (
            "ridge_alpha",
            "gradient_boosting_learning_rate",
        ):
            value = getattr(self, name)

            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{name} must be positive and finite")

    def model_dump(self) -> dict:
        return asdict(self)

    def model_dump_json(
        self,
        *,
        indent: int = 4,
    ) -> str:

        return json.dumps(
            self.model_dump(),
            indent=indent,
        )


def load_environmental_ml_config(
    path: str | Path | None = None,
) -> EnvironmentalMLConfig:
    """Load and validate the environmental ML configuration."""

    config_path = DEFAULT_CONFIG_PATH if path is None else Path(path)

    if not config_path.is_file():
        raise FileNotFoundError(config_path)

    data = json.loads(config_path.read_text(encoding="utf-8-sig"))

    if not isinstance(data, dict):
        raise ValueError("ML configuration must be a JSON object")

    try:
        return EnvironmentalMLConfig(**data)

    except TypeError as error:
        raise ValueError("Invalid environmental ML configuration") from error
