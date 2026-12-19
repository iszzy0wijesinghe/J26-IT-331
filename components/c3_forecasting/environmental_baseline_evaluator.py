"""Evaluate environmental forecasting reference methods."""

import argparse
import json
import math
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalDataset,
    EnvironmentalPartition,
    load_environmental_dataset,
)

DEFAULT_CONFIG_PATH = Path(__file__).with_name("environmental_baseline_config.json")


@dataclass(frozen=True, slots=True)
class EnvironmentalBaselineConfig:
    """Configurable research baseline screening policy."""

    baseline_version: str = "environmental-baseline-1.0.0"

    minimum_examples: int = 20
    minimum_unique_actual_targets: int = 20
    minimum_unique_forecast_origins: int = 20
    minimum_coverage: float = 0.90

    def __post_init__(self) -> None:

        if not isinstance(self.baseline_version, str) or not self.baseline_version.strip():
            raise ValueError("Baseline version is required")

        for name in (
            "minimum_examples",
            "minimum_unique_actual_targets",
            "minimum_unique_forecast_origins",
        ):
            value = getattr(self, name)

            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")

        if (
            isinstance(self.minimum_coverage, bool)
            or not isinstance(
                self.minimum_coverage,
                (int, float),
            )
            or not math.isfinite(self.minimum_coverage)
            or not 0.0 < self.minimum_coverage <= 1.0
        ):
            raise ValueError("Minimum coverage must be between 0 and 1")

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


def load_environmental_baseline_config(
    path: str | Path | None = None,
) -> EnvironmentalBaselineConfig:
    """Load baseline policy configuration."""

    config_path = DEFAULT_CONFIG_PATH if path is None else Path(path)

    if not config_path.is_file():
        raise FileNotFoundError(config_path)

    data = json.loads(config_path.read_text(encoding="utf-8-sig"))

    if not isinstance(data, dict):
        raise ValueError("Baseline configuration must be a JSON object")

    try:
        return EnvironmentalBaselineConfig(**data)

    except TypeError as error:
        raise ValueError("Invalid environmental baseline configuration") from error


def score_predictions(
    actual_values: np.ndarray,
    predicted_values: np.ndarray,
    *,
    actual_ids: tuple[str, ...],
    forecast_origins: tuple[datetime, ...],
    evaluation_mask: np.ndarray | None = None,
) -> dict:
    """Calculate coverage and forecasting errors on available predictions."""

    actual = np.asarray(
        actual_values,
        dtype=np.float64,
    )

    predicted = np.asarray(
        predicted_values,
        dtype=np.float64,
    )

    if actual.ndim != 1 or predicted.ndim != 1:
        raise ValueError("Forecast values must be one-dimensional")

    if actual.shape != predicted.shape:
        raise ValueError("Actual and predicted dimensions do not match")

    total = len(actual)

    if len(actual_ids) != total or len(forecast_origins) != total:
        raise ValueError("Forecast identity dimensions do not match")

    if not np.isfinite(actual).all():
        raise ValueError("Actual target values must be finite")

    if np.isinf(predicted).any():
        raise ValueError("Infinite forecast predictions are invalid")

    valid_mask = np.isfinite(predicted)

    if evaluation_mask is not None:
        common_mask = np.asarray(evaluation_mask)

        if common_mask.shape != actual.shape or common_mask.dtype != np.bool_:
            raise ValueError("Invalid evaluation mask")

        valid_mask &= common_mask

    scored_indices = np.flatnonzero(valid_mask)

    scored_count = len(scored_indices)

    unique_actual_targets = len({actual_ids[index] for index in scored_indices})

    unique_origins = len({forecast_origins[index] for index in scored_indices})

    result = {
        "total_examples": total,
        "scored_examples": scored_count,
        "unscored_examples": (total - scored_count),
        "coverage": (scored_count / total if total else 0.0),
        "unique_actual_targets": (unique_actual_targets),
        "unique_forecast_origins": (unique_origins),
        "mae": None,
        "rmse": None,
        "bias": None,
        "median_absolute_error": None,
        "p90_absolute_error": None,
        "maximum_absolute_error": None,
    }

    if scored_count == 0:
        return result

    errors = predicted[valid_mask] - actual[valid_mask]

    absolute_errors = np.abs(errors)

    if not np.isfinite(errors).all():
        raise ValueError("Forecast error exceeds numeric limits")

    metrics = {
        "mae": float(np.mean(absolute_errors)),
        "rmse": float(np.sqrt(np.mean(np.square(errors)))),
        "bias": float(np.mean(errors)),
        "median_absolute_error": float(np.median(absolute_errors)),
        "p90_absolute_error": float(
            np.percentile(
                absolute_errors,
                90,
            )
        ),
        "maximum_absolute_error": float(np.max(absolute_errors)),
    }

    if not all(math.isfinite(value) for value in metrics.values()):
        raise ValueError("Forecast metrics exceed numeric limits")

    result.update(metrics)

    return result


def assess_baseline_coverage(
    metrics: dict,
    *,
    config: EnvironmentalBaselineConfig,
) -> dict:
    """Screen baseline evidence without asserting forecast reliability."""

    reasons = []

    if metrics["scored_examples"] < config.minimum_examples:
        reasons.append("INSUFFICIENT_SCORED_EXAMPLES")

    if metrics["unique_actual_targets"] < config.minimum_unique_actual_targets:
        reasons.append("INSUFFICIENT_UNIQUE_ACTUAL_TARGETS")

    if metrics["unique_forecast_origins"] < config.minimum_unique_forecast_origins:
        reasons.append("INSUFFICIENT_UNIQUE_FORECAST_ORIGINS")

    if metrics["coverage"] < config.minimum_coverage:
        reasons.append("INSUFFICIENT_COVERAGE")

    return {
        "status": (
            "MEETS_RESEARCH_EVIDENCE_POLICY" if not reasons else "INSUFFICIENT_RESEARCH_EVIDENCE"
        ),
        "eligible_for_research_comparison": (not reasons),
        "reasons": reasons,
        "forecast_reliability_established": False,
        "production_approval": False,
    }


def calculate_improvement_percent(
    *,
    candidate_mae: float | None,
    reference_mae: float | None,
) -> float | None:
    """Calculate relative improvement against a nonzero reference error."""

    if (
        candidate_mae is None
        or reference_mae is None
        or not math.isfinite(candidate_mae)
        or not math.isfinite(reference_mae)
        or candidate_mae < 0
        or reference_mae <= 0
    ):
        return None

    result = (reference_mae - candidate_mae) / reference_mae * 100.0

    return result if math.isfinite(result) else None


def evaluate_baseline_partition(
    partition: EnvironmentalPartition,
    *,
    training_median: float | None,
    config: EnvironmentalBaselineConfig,
) -> dict:
    """Evaluate persistence and a frozen training median."""

    if partition.partition not in (
        "TRAINING",
        "VALIDATION",
    ):
        raise ValueError("Baseline selection cannot use independent test data")

    if training_median is not None:
        if not math.isfinite(training_median):
            raise ValueError("Training median must be finite")

    persistence = np.asarray(
        partition.persistence_predictions,
        dtype=np.float64,
    )

    median_predictions = np.full(
        partition.sample_count,
        np.nan if training_median is None else training_median,
        dtype=np.float64,
    )

    scoring_arguments = {
        "actual_ids": (partition.actual_observation_ids),
        "forecast_origins": (partition.forecast_origins),
    }

    persistence_metrics = score_predictions(
        partition.y,
        persistence,
        **scoring_arguments,
    )

    median_metrics = score_predictions(
        partition.y,
        median_predictions,
        **scoring_arguments,
    )

    common_mask = np.isfinite(persistence) & np.isfinite(median_predictions)

    common_persistence = score_predictions(
        partition.y,
        persistence,
        evaluation_mask=common_mask,
        **scoring_arguments,
    )

    common_median = score_predictions(
        partition.y,
        median_predictions,
        evaluation_mask=common_mask,
        **scoring_arguments,
    )

    return {
        "partition": partition.partition,
        "assessment_type": (
            "IN_SAMPLE_DESCRIPTIVE"
            if partition.partition == "TRAINING"
            else "CHRONOLOGICAL_VALIDATION"
        ),
        "total_examples": (partition.sample_count),
        "persistence": persistence_metrics,
        "training_median": median_metrics,
        "matched_comparison": {
            "common_examples": (common_persistence["scored_examples"]),
            "common_coverage": (common_persistence["coverage"]),
            "persistence": common_persistence,
            "training_median": common_median,
            "persistence_improvement_percent": (
                calculate_improvement_percent(
                    candidate_mae=common_persistence["mae"],
                    reference_mae=common_median["mae"],
                )
            ),
        },
        "research_evidence_policy": (
            assess_baseline_coverage(
                persistence_metrics,
                config=config,
            )
        ),
    }


def evaluate_baseline_group(
    training: EnvironmentalPartition,
    validation: EnvironmentalPartition,
    *,
    config: EnvironmentalBaselineConfig,
) -> dict:
    """Fit a reference median on training targets and evaluate both periods."""

    if training.partition != "TRAINING":
        raise ValueError("Expected training partition")

    if validation.partition != "VALIDATION":
        raise ValueError("Expected validation partition")

    if training.group != validation.group:
        raise ValueError("Training and validation group mismatch")

    if training.feature_names != validation.feature_names:
        raise ValueError("Training and validation feature schema mismatch")

    if set(training.row_ids) & set(validation.row_ids):
        raise ValueError("Training and validation rows overlap")

    if set(training.actual_observation_ids) & set(validation.actual_observation_ids):
        raise ValueError("Training and validation actual targets overlap")

    if (
        training.forecast_origins
        and validation.forecast_origins
        and max(training.forecast_origins) >= min(validation.forecast_origins)
    ):
        raise ValueError("Non-chronological training and validation origins")

    if (
        training.actual_available_timestamps
        and validation.forecast_origins
        and max(training.actual_available_timestamps) >= min(validation.forecast_origins)
    ):
        raise ValueError("Training target availability leaks into validation")

    if not np.isfinite(training.y).all():
        raise ValueError("Invalid training target values")

    training_median = float(np.median(training.y)) if training.sample_count else None

    training_report = evaluate_baseline_partition(
        training,
        training_median=training_median,
        config=config,
    )

    validation_report = evaluate_baseline_partition(
        validation,
        training_median=training_median,
        config=config,
    )

    return {
        **training.group.summary(),
        "training_target_median": (training_median),
        "training": training_report,
        "validation": validation_report,
        "test_evaluated": False,
        "forecast_reliability_established": False,
        "production_approval": False,
    }


def evaluate_environmental_baselines(
    dataset: EnvironmentalDataset,
    *,
    config: EnvironmentalBaselineConfig | None = None,
) -> dict:
    """Evaluate all sensor-horizon groups without opening the test set."""

    if dataset.test_access_enabled:
        raise ValueError("Independent test access must remain disabled")

    if config is None:
        config = load_environmental_baseline_config()

    group_reports = []
    validation_status_counts = Counter()

    training_examples = 0
    training_scored = 0

    validation_examples = 0
    validation_scored = 0

    for group in dataset.groups:
        training = dataset.get_partition(
            sensor_instance_id=group.sensor_instance_id,
            horizon_seconds=group.horizon_seconds,
            partition="TRAINING",
        )

        validation = dataset.get_partition(
            sensor_instance_id=group.sensor_instance_id,
            horizon_seconds=group.horizon_seconds,
            partition="VALIDATION",
        )

        report = evaluate_baseline_group(
            training,
            validation,
            config=config,
        )

        group_reports.append(report)

        train_metrics = report["training"]["persistence"]

        validation_metrics = report["validation"]["persistence"]

        training_examples += train_metrics["total_examples"]

        training_scored += train_metrics["scored_examples"]

        validation_examples += validation_metrics["total_examples"]

        validation_scored += validation_metrics["scored_examples"]

        status = report["validation"]["research_evidence_policy"]["status"]

        validation_status_counts[status] += 1

    return {
        "baseline_version": (config.baseline_version),
        "created_at": (datetime.now(UTC).isoformat()),
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "parent_dataset_sha256": (dataset.parent_dataset_sha256),
        "split_manifest_sha256": (dataset.split_manifest_sha256),
        "feature_count": dataset.feature_count,
        "target_group_count": dataset.group_count,
        "configuration": config.model_dump(),
        "boundaries": dataset.boundary_summary,
        "training_examples": training_examples,
        "training_persistence_scored": (training_scored),
        "training_persistence_coverage": (
            training_scored / training_examples if training_examples else 0.0
        ),
        "validation_examples": validation_examples,
        "validation_persistence_scored": (validation_scored),
        "validation_persistence_coverage": (
            validation_scored / validation_examples if validation_examples else 0.0
        ),
        "validation_eligible_groups": (validation_status_counts["MEETS_RESEARCH_EVIDENCE_POLICY"]),
        "validation_insufficient_evidence_groups": (
            validation_status_counts["INSUFFICIENT_RESEARCH_EVIDENCE"]
        ),
        "validation_status_counts": dict(validation_status_counts),
        "metric_aggregation_policy": (
            "Forecast errors remain separated by sensor, "
            "unit and horizon. Only coverage counts are aggregated."
        ),
        "groups": group_reports,
        "test_evaluated": False,
        "forecast_reliability_established": False,
        "landslide_event_labels_included": False,
        "model_training_authorized": False,
        "production_approval": False,
    }


def main() -> None:
    """Run environmental research baseline evaluation."""

    parser = argparse.ArgumentParser(
        description=("Evaluate multivariate environmental forecasting reference methods")
    )

    parser.add_argument(
        "--dataset-directory",
        required=True,
    )

    parser.add_argument(
        "--split-directory",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=None,
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    args = parser.parse_args()

    config = load_environmental_baseline_config(args.config)

    dataset = load_environmental_dataset(
        dataset_directory=args.dataset_directory,
        split_directory=args.split_directory,
        include_test=False,
    )

    report = evaluate_environmental_baselines(
        dataset,
        config=config,
    )

    output_path = Path(args.output)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    output_path.write_text(
        json.dumps(
            report,
            indent=4,
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "groups"},
            indent=4,
        )
    )

    print(f"Baseline evaluation report: {output_path}")


if __name__ == "__main__":
    main()
