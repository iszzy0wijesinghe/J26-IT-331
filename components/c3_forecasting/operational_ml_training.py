"""Operational candidate model training for GeoNex C3."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import joblib
import numpy as np
from sklearn.pipeline import Pipeline

from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
    load_environmental_ml_config,
)
from components.c3_forecasting.environmental_ml_training import (
    fit_candidate,
    predict_candidate,
    verify_training_pair,
)
from components.c3_forecasting.model_artifacts import (
    runtime_versions,
)
from components.c3_forecasting.operational_ml_adapter import (
    OperationalMLGroup,
    OperationalMLInputs,
    build_operational_ml_inputs,
    load_json,
)

TRAINING_VERSION = "operational-ml-training-1.0.0"

DEFAULT_OUTPUT_ROOT = Path("model_storage/c3/candidates")


def file_sha256(path: Path) -> str:
    """Calculate a file's SHA-256 identity."""

    digest = hashlib.sha256()

    with path.open("rb") as handle:
        for block in iter(
            lambda: handle.read(1024 * 1024),
            b"",
        ):
            digest.update(block)

    return digest.hexdigest()


def canonical_sha256(payload: dict) -> str:
    """Calculate a deterministic report checksum."""

    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def write_json(
    path: Path,
    payload: dict,
) -> None:
    """Write a new artifact without replacing older evidence."""

    with path.open(
        "x",
        encoding="utf-8",
    ) as handle:
        json.dump(
            payload,
            handle,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )

        handle.write("\n")


def calculate_error_metrics(
    actual: np.ndarray,
    predicted: np.ndarray,
) -> dict:
    """Calculate errors on identical finite target observations."""

    actual = np.asarray(
        actual,
        dtype=np.float64,
    )

    predicted = np.asarray(
        predicted,
        dtype=np.float64,
    )

    if actual.ndim != 1:
        raise ValueError("Actual values must be one-dimensional")

    if actual.shape != predicted.shape:
        raise ValueError("Prediction dimensions do not match targets")

    if actual.size == 0:
        raise ValueError("No observations to evaluate")

    if not np.isfinite(actual).all():
        raise ValueError("Invalid actual values")

    if not np.isfinite(predicted).all():
        raise ValueError("Invalid predicted values")

    with np.errstate(
        over="ignore",
        invalid="ignore",
    ):
        residuals = predicted - actual

        mae = float(np.mean(np.abs(residuals)))

        rmse = float(np.sqrt(np.mean(np.square(residuals))))

        bias = float(np.mean(residuals))

    if not all(math.isfinite(value) for value in (mae, rmse, bias)):
        raise ValueError("Non-finite evaluation metrics")

    return {
        "sample_count": int(actual.size),
        "mae": mae,
        "rmse": rmse,
        "bias": bias,
    }


def calculate_improvement_percent(
    *,
    candidate_mae: float,
    baseline_mae: float,
) -> float | None:
    """Calculate improvement over a non-perfect baseline."""

    if (
        not math.isfinite(candidate_mae)
        or not math.isfinite(baseline_mae)
        or candidate_mae < 0
        or baseline_mae < 0
    ):
        raise ValueError("Invalid MAE")

    if baseline_mae == 0:
        return None

    result = 100.0 * (baseline_mae - candidate_mae) / baseline_mae

    if not math.isfinite(result):
        raise ValueError("Non-finite baseline improvement")

    return result


def validate_group(
    group: OperationalMLGroup,
    config: EnvironmentalMLConfig,
) -> tuple[str, ...]:
    """Check operational training and validation readiness."""

    verify_training_pair(
        group.training,
        group.validation,
    )

    training_count = group.training.sample_count

    validation_count = group.validation.sample_count

    if (
        group.planned_training_examples < training_count
        or group.planned_validation_examples < validation_count
    ):
        raise ValueError("Actual sample count exceeds planned sample count")

    if group.training.feature_count != len(group.feature_references):
        raise ValueError("Model feature reference mismatch")

    issues = []

    if training_count < config.minimum_training_examples:
        issues.append("INSUFFICIENT_TRAINING_EXAMPLES")

    if validation_count < config.minimum_validation_examples:
        issues.append("INSUFFICIENT_VALIDATION_EXAMPLES")

    coverage = (
        validation_count / group.planned_validation_examples
        if group.planned_validation_examples
        else 0.0
    )

    if coverage < config.minimum_validation_coverage:
        issues.append("INSUFFICIENT_VALIDATION_COVERAGE")

    if coverage < config.minimum_common_coverage:
        issues.append("INSUFFICIENT_COMMON_TARGET_COVERAGE")

    return tuple(issues)


def evaluate_validation_predictions(
    *,
    group: OperationalMLGroup,
    predictions: np.ndarray,
    config: EnvironmentalMLConfig,
) -> dict:
    """Evaluate a candidate against operational baselines."""

    actual = group.validation.y

    persistence = group.validation.persistence_predictions

    if not np.isfinite(group.training.y).all():
        raise ValueError("Invalid training target values")

    if group.training.sample_count == 0:
        raise ValueError("Training partition is empty")

    training_median = float(np.median(group.training.y))

    median_predictions = np.full(
        actual.shape,
        training_median,
        dtype=np.float64,
    )

    candidate_metrics = calculate_error_metrics(
        actual,
        predictions,
    )

    persistence_metrics = calculate_error_metrics(
        actual,
        persistence,
    )

    median_metrics = calculate_error_metrics(
        actual,
        median_predictions,
    )

    strongest_baseline = min(
        (
            (
                "persistence",
                persistence_metrics["mae"],
            ),
            (
                "training_median",
                median_metrics["mae"],
            ),
        ),
        key=lambda item: (
            item[1],
            item[0],
        ),
    )

    baseline_name, baseline_mae = strongest_baseline

    improvement = calculate_improvement_percent(
        candidate_mae=candidate_metrics["mae"],
        baseline_mae=baseline_mae,
    )

    scored_count = candidate_metrics["sample_count"]

    planned_count = group.planned_validation_examples

    if scored_count > planned_count:
        raise ValueError("Scored examples exceed planned validation examples")

    coverage = scored_count / planned_count if planned_count else 0.0

    reasons = []

    if scored_count < config.minimum_validation_examples:
        reasons.append("INSUFFICIENT_SCORED_EXAMPLES")

    if coverage < config.minimum_validation_coverage:
        reasons.append("INSUFFICIENT_VALIDATION_COVERAGE")

    if coverage < config.minimum_common_coverage:
        reasons.append("INSUFFICIENT_COMMON_TARGET_COVERAGE")

    if improvement is None:
        reasons.append("PERFECT_BASELINE_CANNOT_BE_IMPROVED")

    elif improvement < config.minimum_improvement_percent:
        reasons.append("INSUFFICIENT_BASELINE_IMPROVEMENT")

    return {
        "validation_examples": scored_count,
        "planned_validation_examples": planned_count,
        "validation_coverage": coverage,
        "common_target_count": scored_count,
        "common_target_coverage": coverage,
        "candidate_metrics": candidate_metrics,
        "persistence_metrics": persistence_metrics,
        "training_median_metrics": median_metrics,
        "training_median": training_median,
        "strongest_baseline": baseline_name,
        "strongest_baseline_mae": baseline_mae,
        "improvement_percent": improvement,
        "eligible_for_selection": not reasons,
        "rejection_reasons": reasons,
    }


def candidate_rank(
    result: dict,
) -> tuple[float, float, str]:
    """Rank eligible candidates deterministically."""

    return (
        result["validation"]["candidate_metrics"]["mae"],
        result["validation"]["candidate_metrics"]["rmse"],
        result["model_name"],
    )


def train_group_candidates(
    *,
    group: OperationalMLGroup,
    config: EnvironmentalMLConfig,
) -> tuple[dict, Pipeline | None]:
    """Train candidates without accessing independent test data."""

    report = {
        **group.summary(),
        "status": "NOT_TRAINED",
        "candidate_count": 0,
        "fitted_candidate_count": 0,
        "eligible_candidate_count": 0,
        "selected_candidate": None,
        "candidates": [],
        "issues": [],
        "independent_test_loaded": False,
        "production_approval": False,
    }

    issues = validate_group(
        group,
        config,
    )

    if issues:
        report["status"] = "INSUFFICIENT_EVIDENCE"

        report["issues"] = list(issues)

        return report, None

    selected_result = None

    selected_pipeline = None

    for model_name in config.candidate_models:
        report["candidate_count"] += 1

        candidate = {
            "model_name": model_name,
            "status": "NOT_FITTED",
            "eligible_for_selection": False,
            "validation": None,
            "error": None,
        }

        try:
            pipeline, _ = fit_candidate(
                group.training,
                model_name=model_name,
                config=config,
            )

            report["fitted_candidate_count"] += 1

            predictions = predict_candidate(
                pipeline,
                group.validation,
                model_name=model_name,
            )

            validation = evaluate_validation_predictions(
                group=group,
                predictions=predictions,
                config=config,
            )

            candidate["validation"] = validation

            candidate["eligible_for_selection"] = validation["eligible_for_selection"]

            if validation["eligible_for_selection"]:
                candidate["status"] = "VALIDATION_POLICY_PASSED"

                report["eligible_candidate_count"] += 1

                if selected_result is None or candidate_rank(candidate) < candidate_rank(
                    selected_result
                ):
                    selected_result = candidate

                    selected_pipeline = pipeline

            else:
                candidate["status"] = "VALIDATION_POLICY_FAILED"

        except (
            ValueError,
            FloatingPointError,
            ArithmeticError,
        ) as error:
            candidate["status"] = "CANDIDATE_EXECUTION_FAILED"

            candidate["error"] = str(error)

        report["candidates"].append(candidate)

    if selected_result is None:
        report["status"] = "NO_VALIDATION_WINNER"

        return report, None

    report["status"] = "SELECTED_FOR_INDEPENDENT_EVALUATION"

    report["selected_candidate"] = selected_result["model_name"]

    report["selected_validation"] = selected_result["validation"]

    return report, selected_pipeline


def save_selected_candidate(
    *,
    run_directory: Path,
    group: OperationalMLGroup,
    pipeline: Pipeline,
    training_report: dict,
    config: EnvironmentalMLConfig,
) -> dict:
    """Persist a validation-selected development candidate."""

    model_id = uuid4().hex

    model_directory = run_directory / model_id

    model_directory.mkdir(
        parents=False,
        exist_ok=False,
    )

    model_path = model_directory / "model.joblib"

    joblib.dump(
        pipeline,
        model_path,
        compress=3,
    )

    metadata = {
        "candidate_version": TRAINING_VERSION,
        "model_id": model_id,
        "model_name": (training_report["selected_candidate"]),
        "candidate_status": ("AWAITING_INDEPENDENT_EVALUATION"),
        "created_at": datetime.now(UTC).isoformat(),
        "source_origin": group.source_origin,
        "zone_id": group.group.zone_id,
        "target_sensor_instance_id": (group.group.sensor_instance_id),
        "target_family": group.group.family,
        "target_canonical_unit": (group.group.canonical_unit),
        "target_calibration_version": (group.calibration_version),
        "horizon_seconds": (group.group.horizon_seconds),
        "training_dataset_sha256": (group.dataset_sha256),
        "training_split_sha256": group.split_sha256,
        **group.configuration_hashes,
        "model_artifact_sha256": file_sha256(model_path),
        "feature_references": [
            reference.model_dump(mode="json") for reference in group.feature_references
        ],
        "feature_names": list(group.training.feature_names),
        "ml_configuration": json.loads(config.model_dump_json()),
        "runtime_versions": runtime_versions(),
        "training_example_count": (group.training.sample_count),
        "validation_example_count": (group.validation.sample_count),
        "planned_test_examples": (group.planned_test_examples),
        "latest_training_origin": max(group.training.forecast_origins).isoformat(),
        "latest_training_actual_available_at": max(
            group.training.actual_available_timestamps
        ).isoformat(),
        "latest_validation_origin": max(group.validation.forecast_origins).isoformat(),
        "latest_validation_actual_available_at": max(
            group.validation.actual_available_timestamps
        ).isoformat(),
        "training_row_ids": list(group.training.row_ids),
        "validation_row_ids": list(group.validation.row_ids),
        "validation_results": (training_report["selected_validation"]),
        "independent_test_completed": False,
        "independently_verified": False,
        "operational_registry_registered": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    metadata["candidate_metadata_sha256"] = canonical_sha256(metadata)

    metadata_path = model_directory / "candidate_metadata.json"

    write_json(
        metadata_path,
        metadata,
    )

    return {
        "model_id": model_id,
        "model_name": metadata["model_name"],
        "candidate_directory": model_id,
        "model_file": "model.joblib",
        "metadata_file": "candidate_metadata.json",
        "model_artifact_sha256": (metadata["model_artifact_sha256"]),
        "candidate_metadata_sha256": (metadata["candidate_metadata_sha256"]),
        "metadata_file_sha256": file_sha256(metadata_path),
        "candidate_status": (metadata["candidate_status"]),
    }


def run_operational_training(
    *,
    inputs: OperationalMLInputs,
    config: EnvironmentalMLConfig,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
    acknowledge_development_training: bool = False,
) -> dict:
    """Train and persist operational development candidates."""

    if not acknowledge_development_training:
        raise ValueError("Development training acknowledgement required")

    for group in inputs.groups:
        if (
            group.source_origin != inputs.source_origin
            or group.dataset_sha256 != inputs.dataset_sha256
            or group.split_sha256 != inputs.split_sha256
        ):
            raise ValueError("Operational training input identity mismatch")

    run_id = (
        "operational_training_"
        + datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        + "_"
        + uuid4().hex[:8]
    )

    run_directory = Path(output_root) / run_id

    run_directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    group_reports = []

    artifacts = []

    for group in inputs.groups:
        group_report, selected_pipeline = train_group_candidates(
            group=group,
            config=config,
        )

        if selected_pipeline is not None:
            artifact = save_selected_candidate(
                run_directory=run_directory,
                group=group,
                pipeline=selected_pipeline,
                training_report=group_report,
                config=config,
            )

            group_report["artifact"] = artifact

            artifacts.append(artifact)

        else:
            group_report["artifact"] = None

        group_reports.append(group_report)

    fitted_count = sum(group["fitted_candidate_count"] for group in group_reports)

    if not inputs.groups:
        status = "NO_ELIGIBLE_TRAINING_GROUPS"

    elif artifacts:
        status = "CANDIDATES_AWAITING_INDEPENDENT_EVALUATION"

    elif fitted_count:
        status = "NO_VALIDATION_WINNERS"

    else:
        status = "NO_CANDIDATES_TRAINED"

    report = {
        "training_version": TRAINING_VERSION,
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
        "status": status,
        "source_origin": inputs.source_origin,
        "dataset_sha256": inputs.dataset_sha256,
        "split_sha256": inputs.split_sha256,
        "ml_configuration": json.loads(config.model_dump_json()),
        "runtime_versions": runtime_versions(),
        "prepared_group_count": len(inputs.groups),
        "rejected_adapter_group_count": len(inputs.rejected_groups),
        "attempted_candidate_count": sum(group["candidate_count"] for group in group_reports),
        "fitted_candidate_count": fitted_count,
        "validation_eligible_candidate_count": sum(
            group["eligible_candidate_count"] for group in group_reports
        ),
        "selected_candidate_count": len(artifacts),
        "selected_candidate_horizons_seconds": sorted(
            {group["horizon_seconds"] for group in group_reports if group["artifact"] is not None}
        ),
        "groups": group_reports,
        "rejected_adapter_groups": list(inputs.rejected_groups),
        "artifacts": artifacts,
        "development_training_requested": True,
        "models_trained": fitted_count > 0,
        "independent_test_loaded": False,
        "independent_test_completed": False,
        "operational_models_registered": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["training_report_sha256"] = canonical_sha256(report)

    write_json(
        run_directory / "training_report.json",
        report,
    )

    return report


def main() -> None:
    """Run operational candidate training from verified files."""

    parser = argparse.ArgumentParser(
        description=("Train GeoNex operational development candidates")
    )

    parser.add_argument(
        "--dataset",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--split",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
    )

    parser.add_argument(
        "--acknowledge-development-training",
        action="store_true",
    )

    args = parser.parse_args()

    if not args.acknowledge_development_training:
        parser.error("--acknowledge-development-training is required")

    inputs = build_operational_ml_inputs(
        dataset=load_json(args.dataset),
        split=load_json(args.split),
    )

    config = load_environmental_ml_config()

    report = run_operational_training(
        inputs=inputs,
        config=config,
        output_root=args.output_root,
        acknowledge_development_training=(args.acknowledge_development_training),
    )

    print(
        json.dumps(
            report,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Training report:",
        args.output_root / report["run_id"] / "training_report.json",
    )


if __name__ == "__main__":
    main()
