"""Train multivariate environmental forecasting research candidates."""

import argparse
import gzip
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import joblib
import numpy as np
import sklearn
from sklearn.ensemble import (
    HistGradientBoostingRegressor,
    RandomForestRegressor,
)
from sklearn.feature_selection import (
    SelectKBest,
    f_regression,
)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from components.c3_forecasting.environmental_baseline_evaluator import (
    calculate_improvement_percent,
    score_predictions,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalDataset,
    EnvironmentalPartition,
    load_environmental_dataset,
)
from components.c3_forecasting.environmental_dataset_splitter import (
    file_sha256,
    read_json,
)
from components.c3_forecasting.environmental_ml_config import (
    SUPPORTED_MODELS,
    EnvironmentalMLConfig,
    load_environmental_ml_config,
)


def is_residual_model(
    model_name: str,
) -> bool:
    """Determine whether a model predicts measurement changes."""

    if model_name not in SUPPORTED_MODELS:
        raise ValueError(f"Unknown candidate model: {model_name}")

    return model_name.startswith("residual_")


def build_model_pipeline(
    *,
    model_name: str,
    feature_count: int,
    config: EnvironmentalMLConfig,
) -> Pipeline:
    """Create a model with training-only preprocessing."""

    if model_name not in SUPPORTED_MODELS:
        raise ValueError(f"Unsupported model: {model_name}")

    if type(feature_count) is not int or feature_count < 1:
        raise ValueError("Invalid feature count")

    base_name = model_name.removeprefix("residual_")

    selected_features = min(
        config.maximum_selected_features,
        feature_count,
    )

    steps = [
        (
            "imputer",
            SimpleImputer(
                strategy="median",
                add_indicator=True,
                keep_empty_features=True,
            ),
        ),
    ]

    if base_name == "ridge":
        steps.append(
            (
                "scaler",
                StandardScaler(),
            )
        )

    steps.append(
        (
            "feature_selector",
            SelectKBest(
                score_func=f_regression,
                k=selected_features,
            ),
        )
    )

    if base_name == "ridge":
        regressor = Ridge(
            alpha=config.ridge_alpha,
        )

    elif base_name == "random_forest":
        regressor = RandomForestRegressor(
            n_estimators=(config.random_forest_estimators),
            max_depth=(config.random_forest_max_depth),
            min_samples_leaf=(config.random_forest_min_samples_leaf),
            max_features=(config.random_forest_max_features),
            n_jobs=(config.random_forest_jobs),
            random_state=(config.random_state),
        )

    elif base_name == "hist_gradient_boosting":
        regressor = HistGradientBoostingRegressor(
            max_iter=(config.gradient_boosting_iterations),
            learning_rate=(config.gradient_boosting_learning_rate),
            max_leaf_nodes=(config.gradient_boosting_max_leaf_nodes),
            min_samples_leaf=(config.gradient_boosting_min_samples_leaf),
            early_stopping=False,
            random_state=(config.random_state),
        )

    else:
        raise ValueError(f"Unsupported base model: {base_name}")

    steps.append(("regressor", regressor))

    return Pipeline(steps)


def training_mask_for_model(
    partition: EnvironmentalPartition,
    *,
    model_name: str,
) -> np.ndarray:
    """Determine which observations are eligible for model fitting."""

    if partition.partition != "TRAINING":
        raise ValueError("Only training data can be used for model fitting")

    if not np.isfinite(partition.y).all():
        raise ValueError("Training target values must be finite")

    if np.isinf(partition.X).any():
        raise ValueError("Infinite feature values are not supported")

    mask = np.ones(
        partition.sample_count,
        dtype=bool,
    )

    if is_residual_model(model_name):
        mask &= np.isfinite(partition.persistence_predictions)

    return mask


def fit_candidate(
    partition: EnvironmentalPartition,
    *,
    model_name: str,
    config: EnvironmentalMLConfig,
) -> tuple[Pipeline, int]:
    """Fit one direct or residual environmental forecasting model."""

    mask = training_mask_for_model(
        partition,
        model_name=model_name,
    )

    count = int(mask.sum())

    indices = np.flatnonzero(mask)

    unique_actual_targets = len({partition.actual_observation_ids[index] for index in indices})

    unique_origins = len({partition.forecast_origins[index] for index in indices})

    minimum = config.minimum_training_examples

    if (
        min(
            count,
            unique_actual_targets,
            unique_origins,
        )
        < minimum
    ):
        raise ValueError("Insufficient independent training evidence")

    X_train = partition.X[mask]

    y_train = partition.y[mask]

    if is_residual_model(model_name):
        y_train = y_train - partition.persistence_predictions[mask]

    if not np.isfinite(y_train).all():
        raise ValueError("Non-finite training targets")

    pipeline = build_model_pipeline(
        model_name=model_name,
        feature_count=partition.feature_count,
        config=config,
    )

    pipeline.fit(
        X_train,
        y_train,
    )

    return (
        pipeline,
        count,
    )


def predict_candidate(
    pipeline: Pipeline,
    partition: EnvironmentalPartition,
    *,
    model_name: str,
) -> np.ndarray:
    """Predict direct values or reconstruct values from residuals."""

    if np.isinf(partition.X).any():
        raise ValueError("Infinite forecast features")

    predictions = np.full(
        partition.sample_count,
        np.nan,
        dtype=np.float64,
    )

    mask = np.ones(
        partition.sample_count,
        dtype=bool,
    )

    residual_model = is_residual_model(model_name)

    if residual_model:
        mask &= np.isfinite(partition.persistence_predictions)

    if not mask.any():
        return predictions

    estimates = np.asarray(
        pipeline.predict(partition.X[mask]),
        dtype=np.float64,
    )

    if estimates.shape != (int(mask.sum()),):
        raise ValueError("Invalid candidate prediction dimensions")

    if residual_model:
        estimates = partition.persistence_predictions[mask] + estimates

    if not np.isfinite(estimates).all():
        raise ValueError("Candidate produced non-finite predictions")

    predictions[mask] = estimates

    return predictions


def evaluate_candidate(
    validation: EnvironmentalPartition,
    *,
    predictions: np.ndarray,
    training_median: float,
    config: EnvironmentalMLConfig,
) -> dict:
    """Compare a candidate against the strongest matched baseline."""

    if validation.partition != "VALIDATION":
        raise ValueError("Candidate selection requires validation data")

    actual = validation.y

    persistence = np.asarray(
        validation.persistence_predictions,
        dtype=np.float64,
    )

    median_predictions = np.full(
        validation.sample_count,
        training_median,
        dtype=np.float64,
    )

    scoring_arguments = {
        "actual_ids": (validation.actual_observation_ids),
        "forecast_origins": (validation.forecast_origins),
    }

    candidate_metrics = score_predictions(
        actual,
        predictions,
        **scoring_arguments,
    )

    common_mask = (
        np.isfinite(predictions) & np.isfinite(persistence) & np.isfinite(median_predictions)
    )

    candidate_common = score_predictions(
        actual,
        predictions,
        evaluation_mask=common_mask,
        **scoring_arguments,
    )

    persistence_common = score_predictions(
        actual,
        persistence,
        evaluation_mask=common_mask,
        **scoring_arguments,
    )

    median_common = score_predictions(
        actual,
        median_predictions,
        evaluation_mask=common_mask,
        **scoring_arguments,
    )

    median_on_candidate = score_predictions(
        actual,
        median_predictions,
        evaluation_mask=np.isfinite(predictions),
        **scoring_arguments,
    )

    baseline_maes = {
        "persistence": persistence_common["mae"],
        "training_median": median_common["mae"],
    }

    available_baselines = {
        name: value for name, value in baseline_maes.items() if value is not None
    }

    strongest_baseline = (
        min(
            available_baselines,
            key=available_baselines.get,
        )
        if available_baselines
        else None
    )

    strongest_mae = (
        available_baselines[strongest_baseline] if strongest_baseline is not None else None
    )

    improvement = calculate_improvement_percent(
        candidate_mae=candidate_common["mae"],
        reference_mae=strongest_mae,
    )

    median_improvement = calculate_improvement_percent(
        candidate_mae=candidate_metrics["mae"],
        reference_mae=median_on_candidate["mae"],
    )

    reasons = []

    minimum_validation = config.minimum_validation_examples

    if (
        min(
            candidate_metrics["scored_examples"],
            candidate_metrics["unique_actual_targets"],
            candidate_metrics["unique_forecast_origins"],
        )
        < minimum_validation
    ):
        reasons.append("INSUFFICIENT_VALIDATION_EVIDENCE")

    if candidate_metrics["coverage"] < config.minimum_validation_coverage:
        reasons.append("INSUFFICIENT_CANDIDATE_COVERAGE")

    if (
        min(
            candidate_common["scored_examples"],
            candidate_common["unique_actual_targets"],
            candidate_common["unique_forecast_origins"],
        )
        < minimum_validation
    ):
        reasons.append("INSUFFICIENT_MATCHED_EVIDENCE")

    if candidate_common["coverage"] < config.minimum_common_coverage:
        reasons.append("INSUFFICIENT_MATCHED_COVERAGE")

    if improvement is None or improvement < config.minimum_improvement_percent:
        reasons.append("INSUFFICIENT_IMPROVEMENT_OVER_STRONGEST_BASELINE")

    if median_improvement is None or median_improvement < 0.0:
        reasons.append("DOES_NOT_IMPROVE_MEDIAN_ON_CANDIDATE_TARGETS")

    return {
        "candidate_metrics": candidate_metrics,
        "matched_comparison": {
            "candidate": candidate_common,
            "persistence": persistence_common,
            "training_median": median_common,
            "strongest_baseline": strongest_baseline,
            "strongest_baseline_mae": strongest_mae,
            "improvement_percent": improvement,
        },
        "median_on_candidate_targets": (median_on_candidate),
        "improvement_over_median_on_candidate_targets": (median_improvement),
        "eligible_for_independent_evaluation": (not reasons),
        "rejection_reasons": reasons,
        "production_approval": False,
    }


def verify_training_pair(
    training: EnvironmentalPartition,
    validation: EnvironmentalPartition,
) -> None:
    """Reject incompatible or temporally overlapping partitions."""

    if training.partition != "TRAINING" or validation.partition != "VALIDATION":
        raise ValueError("Expected training and validation partitions")

    if training.group != validation.group:
        raise ValueError("Training group mismatch")

    if training.feature_names != validation.feature_names:
        raise ValueError("Training feature schema mismatch")

    if set(training.row_ids) & set(validation.row_ids):
        raise ValueError("Training and validation feature rows overlap")

    if set(training.actual_observation_ids) & set(validation.actual_observation_ids):
        raise ValueError("Training and validation actual targets overlap")

    if (
        training.forecast_origins
        and validation.forecast_origins
        and max(training.forecast_origins) >= min(validation.forecast_origins)
    ):
        raise ValueError("Non-chronological training partitions")

    if (
        training.actual_available_timestamps
        and validation.forecast_origins
        and max(training.actual_available_timestamps) >= min(validation.forecast_origins)
    ):
        raise ValueError("Late training labels leak into validation")


def verify_baseline_report(
    baseline_report: dict,
    dataset: EnvironmentalDataset,
) -> None:
    """Ensure the reference report belongs to the current dataset."""

    if (
        baseline_report.get("status") != "COMPLETED"
        or baseline_report.get("data_purpose") != "RESEARCH"
    ):
        raise ValueError("Completed research baseline report required")

    if baseline_report.get("test_evaluated") is not False:
        raise ValueError("Independent test must remain unevaluated")

    if baseline_report.get("parent_dataset_sha256") != dataset.parent_dataset_sha256:
        raise ValueError("Baseline feature dataset identity mismatch")

    if baseline_report.get("split_manifest_sha256") != dataset.split_manifest_sha256:
        raise ValueError("Baseline split identity mismatch")

    if (
        baseline_report.get("feature_count") != dataset.feature_count
        or baseline_report.get("target_group_count") != dataset.group_count
    ):
        raise ValueError("Baseline dataset dimensions mismatch")


def nullable_float(
    value: float,
) -> float | None:
    """Serialize unavailable predictions as JSON null."""

    value = float(value)

    return value if np.isfinite(value) else None


def write_validation_predictions(
    handle,
    *,
    model_name: str,
    validation: EnvironmentalPartition,
    predictions: np.ndarray,
) -> None:
    """Preserve individual validation results for later error analysis."""

    for index in range(validation.sample_count):
        record = {
            **validation.group.summary(),
            "model_name": model_name,
            "partition": "VALIDATION",
            "row_id": validation.row_ids[index],
            "forecast_origin": (validation.forecast_origins[index].isoformat()),
            "target_at": (validation.target_timestamps[index].isoformat()),
            "actual_available_at": (validation.actual_available_timestamps[index].isoformat()),
            "actual_observation_id": (validation.actual_observation_ids[index]),
            "actual_value": float(validation.y[index]),
            "predicted_value": nullable_float(predictions[index]),
            "persistence_prediction": nullable_float(validation.persistence_predictions[index]),
            "production_approval": False,
        }

        handle.write(
            json.dumps(
                record,
                allow_nan=False,
                separators=(",", ":"),
            )
            + "\n"
        )


def run_environmental_ml_experiment(
    dataset: EnvironmentalDataset,
    *,
    baseline_report_path: str | Path,
    output_root: str | Path,
    config: EnvironmentalMLConfig,
    acknowledge_provisional_research: bool = False,
    sensor_instance_id: str | None = None,
    horizon_seconds: int | None = None,
) -> Path:
    """Train experimental candidates without promoting production models."""

    if acknowledge_provisional_research is not True:
        raise PermissionError("Provisional research acknowledgement is required")

    if dataset.test_access_enabled:
        raise ValueError("Independent test access must remain disabled")

    baseline_report_path = Path(baseline_report_path)

    baseline_report = read_json(baseline_report_path)

    verify_baseline_report(
        baseline_report,
        dataset,
    )

    selected_groups = [
        group
        for group in dataset.groups
        if (sensor_instance_id is None or group.sensor_instance_id == sensor_instance_id)
        and (horizon_seconds is None or group.horizon_seconds == horizon_seconds)
    ]

    if not selected_groups:
        raise ValueError("No matching environmental forecasting groups")

    output_root = Path(output_root)

    output_root.mkdir(
        parents=True,
        exist_ok=True,
    )

    run_name = (
        "hh_environmental_ml_"
        + datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        + "_"
        + uuid4().hex[:8]
    )

    output_directory = output_root / run_name

    group_reports = []

    total_fitted = 0
    total_eligible = 0
    total_skipped = 0
    validation_prediction_count = 0

    experiment_start = perf_counter()

    with TemporaryDirectory(
        dir=output_root,
        prefix=".environmental_ml_",
    ) as temporary_directory:
        run_directory = Path(temporary_directory) / run_name

        run_directory.mkdir()

        models_directory = run_directory / "models"

        models_directory.mkdir()

        predictions_path = run_directory / "validation_predictions.jsonl.gz"

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as prediction_handle:
            for group_index, group in enumerate(
                selected_groups,
                start=1,
            ):
                print(
                    f"[{group_index}/{len(selected_groups)}] "
                    f"{group.sensor_instance_id} "
                    f"{group.horizon_seconds}s",
                    flush=True,
                )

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

                verify_training_pair(
                    training,
                    validation,
                )

                candidate_reports = []

                group_directory = models_directory / f"group_{group_index:03d}"

                group_directory.mkdir()

                for model_name in config.candidate_models:
                    model_start = perf_counter()

                    print(
                        f"  Training {model_name}...",
                        flush=True,
                    )

                    train_mask = training_mask_for_model(
                        training,
                        model_name=model_name,
                    )

                    train_indices = np.flatnonzero(train_mask)

                    training_evidence = min(
                        len(train_indices),
                        len({training.actual_observation_ids[index] for index in train_indices}),
                        len({training.forecast_origins[index] for index in train_indices}),
                    )

                    if (
                        training_evidence < config.minimum_training_examples
                        or validation.sample_count < config.minimum_validation_examples
                    ):
                        candidate_reports.append(
                            {
                                "model_name": model_name,
                                "status": "SKIPPED",
                                "reason": ("INSUFFICIENT_TRAINING_OR_VALIDATION_EVIDENCE"),
                                "eligible_for_independent_evaluation": False,
                                "production_approval": False,
                            }
                        )

                        total_skipped += 1

                        continue

                    pipeline, fitted_count = fit_candidate(
                        training,
                        model_name=model_name,
                        config=config,
                    )

                    predictions = predict_candidate(
                        pipeline,
                        validation,
                        model_name=model_name,
                    )

                    training_median = float(np.median(training.y))

                    evaluation = evaluate_candidate(
                        validation,
                        predictions=predictions,
                        training_median=training_median,
                        config=config,
                    )

                    artifact_path = group_directory / f"{model_name}.joblib"

                    artifact = {
                        "artifact_version": (config.ml_version),
                        "data_purpose": "RESEARCH",
                        "model_name": model_name,
                        "residual_model": (is_residual_model(model_name)),
                        "group": group.summary(),
                        "feature_names": list(training.feature_names),
                        "configuration": (config.model_dump()),
                        "parent_dataset_sha256": (dataset.parent_dataset_sha256),
                        "split_manifest_sha256": (dataset.split_manifest_sha256),
                        "scikit_learn_version": (sklearn.__version__),
                        "pipeline": pipeline,
                        "production_approval": False,
                    }

                    joblib.dump(
                        artifact,
                        artifact_path,
                        compress=3,
                    )

                    write_validation_predictions(
                        prediction_handle,
                        model_name=model_name,
                        validation=validation,
                        predictions=predictions,
                    )

                    validation_prediction_count += validation.sample_count

                    selected_feature_count = int(
                        pipeline.named_steps["feature_selector"].get_support().sum()
                    )

                    candidate_report = {
                        "model_name": model_name,
                        "status": "FITTED",
                        "training_examples": fitted_count,
                        "selected_feature_count": (selected_feature_count),
                        "artifact_path": (artifact_path.relative_to(run_directory).as_posix()),
                        "artifact_sha256": (file_sha256(artifact_path)),
                        "elapsed_seconds": (perf_counter() - model_start),
                        **evaluation,
                    }

                    candidate_reports.append(candidate_report)

                    total_fitted += 1

                    if evaluation["eligible_for_independent_evaluation"]:
                        total_eligible += 1

                    mae = evaluation["candidate_metrics"]["mae"]

                    improvement = evaluation["matched_comparison"]["improvement_percent"]

                    print(
                        f"    MAE={mae}; "
                        f"matched improvement={improvement}; "
                        f"eligible="
                        f"{evaluation['eligible_for_independent_evaluation']}",
                        flush=True,
                    )

                group_reports.append(
                    {
                        **group.summary(),
                        "training_examples": (training.sample_count),
                        "validation_examples": (validation.sample_count),
                        "candidates": (candidate_reports),
                        "champion_selected": False,
                        "test_evaluated": False,
                        "production_approval": False,
                    }
                )

        report = {
            "ml_version": config.ml_version,
            "status": "COMPLETED",
            "created_at": (datetime.now(UTC).isoformat()),
            "data_purpose": "RESEARCH",
            "assessment_context": "RETROSPECTIVE",
            "research_fit_executed": total_fitted > 0,
            "provisional_metadata_acknowledged": True,
            "parent_dataset_sha256": (dataset.parent_dataset_sha256),
            "split_manifest_sha256": (dataset.split_manifest_sha256),
            "baseline_report_sha256": (file_sha256(baseline_report_path)),
            "configuration": (config.model_dump()),
            "scikit_learn_version": (sklearn.__version__),
            "feature_count": dataset.feature_count,
            "available_group_count": dataset.group_count,
            "evaluated_group_count": len(selected_groups),
            "candidate_attempt_count": (len(selected_groups) * len(config.candidate_models)),
            "fitted_candidate_count": total_fitted,
            "eligible_candidate_count": total_eligible,
            "skipped_candidate_count": total_skipped,
            "validation_prediction_count": (validation_prediction_count),
            "validation_prediction_file": (predictions_path.name),
            "validation_prediction_sha256": (file_sha256(predictions_path)),
            "elapsed_seconds": (perf_counter() - experiment_start),
            "groups": group_reports,
            "champion_selected": False,
            "test_evaluated": False,
            "forecast_reliability_established": False,
            "landslide_event_labels_included": False,
            "model_training_authorized": False,
            "production_approval": False,
        }

        report_path = run_directory / "environmental_ml_report.json"

        report_path.write_text(
            json.dumps(
                report,
                indent=4,
                allow_nan=False,
            ),
            encoding="utf-8",
        )

        run_directory.rename(output_directory)

    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "groups"},
            indent=4,
        )
    )

    print(f"Environmental ML experiment: {output_directory}")

    return output_directory


def main() -> None:
    """Run a retrospective environmental forecasting experiment."""

    parser = argparse.ArgumentParser(
        description=("Train direct and residual environmental forecasting research candidates")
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
        "--baseline-report",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=None,
    )

    parser.add_argument(
        "--output-root",
        default="experiments/c3/research_runs",
    )

    parser.add_argument(
        "--sensor",
        default=None,
    )

    parser.add_argument(
        "--horizon-seconds",
        type=int,
        default=None,
    )

    parser.add_argument(
        "--acknowledge-provisional-research",
        action="store_true",
    )

    args = parser.parse_args()

    if not args.acknowledge_provisional_research:
        parser.error(
            "The --acknowledge-provisional-research flag is required for experimental fitting"
        )

    config = load_environmental_ml_config(args.config)

    dataset = load_environmental_dataset(
        dataset_directory=args.dataset_directory,
        split_directory=args.split_directory,
        include_test=False,
    )

    run_environmental_ml_experiment(
        dataset,
        baseline_report_path=args.baseline_report,
        output_root=args.output_root,
        config=config,
        acknowledge_provisional_research=(args.acknowledge_provisional_research),
        sensor_instance_id=args.sensor,
        horizon_seconds=args.horizon_seconds,
    )


if __name__ == "__main__":
    main()
