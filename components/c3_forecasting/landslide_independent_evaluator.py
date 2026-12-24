"""Independent development evaluation of landslide classifiers."""

import argparse
import hashlib
import io
import json
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
import sklearn
from pydantic import BaseModel, ConfigDict, Field
from sklearn.linear_model import LogisticRegression

from components.c3_forecasting.landslide_ml_training import (
    build_feature_matrix,
    build_label_vector,
    calculate_brier_improvement,
    evaluate_classifier_scores,
    load_json_document,
    predict_positive_scores,
    verify_training_documents,
    write_json_document,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

EVALUATION_VERSION = "landslide-independent-evaluator-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "landslide_evaluation_config.json"


class LandslideEvaluationConfig(BaseModel):
    """Development evaluation and calibration policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        allow_inf_nan=False,
    )

    evaluation_version: str = "landslide-evaluation-policy-1.0.0"

    minimum_test_examples: int = Field(
        default=30,
        ge=2,
    )

    minimum_test_examples_per_class: int = Field(
        default=5,
        ge=1,
    )

    minimum_brier_improvement_percent: float = Field(
        default=1.0,
        ge=0.0,
        le=100.0,
    )

    minimum_average_precision_lift: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
    )

    minimum_calibration_examples: int = Field(
        default=50,
        ge=2,
    )

    minimum_calibration_examples_per_class: int = Field(
        default=10,
        ge=1,
    )

    calibration_probability_clip: float = Field(
        default=0.000001,
        gt=0.0,
        lt=0.5,
    )

    calibration_max_iterations: int = Field(
        default=1000,
        ge=1,
    )

    random_state: int = Field(
        default=42,
        ge=0,
        le=4294967295,
    )


def load_landslide_evaluation_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> LandslideEvaluationConfig:
    """Load the independent evaluation policy."""

    return LandslideEvaluationConfig.model_validate(load_json_document(path))


def verify_document_checksum(
    document: dict,
    checksum_field: str,
) -> None:
    """Verify the canonical checksum of a report."""

    payload = dict(document)

    expected_checksum = payload.pop(
        checksum_field,
        None,
    )

    if expected_checksum is None or canonical_sha256(payload) != expected_checksum:
        raise ValueError(f"Invalid document checksum: {checksum_field}")


def verify_training_report(
    *,
    dataset: dict,
    split_report: dict,
    training_report: dict,
) -> None:
    """Verify the training report and parent identities."""

    verify_training_documents(
        dataset=dataset,
        split_report=split_report,
    )

    verify_document_checksum(
        training_report,
        "training_report_sha256",
    )

    if training_report["dataset_sha256"] != dataset["dataset_sha256"]:
        raise ValueError("Training dataset identity mismatch")

    if training_report["split_report_sha256"] != split_report["split_report_sha256"]:
        raise ValueError("Training split identity mismatch")

    if training_report["source_origin"] != dataset["source_origin"]:
        raise ValueError("Training source identity mismatch")

    if not training_report["development_training_only"]:
        raise ValueError("Expected development training report")

    for field in (
        "independent_test_used_for_training",
        "independent_test_used_for_selection",
        "independent_test_evaluated",
    ):
        if training_report.get(field) is not False:
            raise ValueError(f"Independent test isolation failed: {field}")

    selected_groups = [
        group["group_id"]
        for group in training_report["groups"]
        if group["selected_candidate"] is not None
    ]

    artifact_groups = [artifact["group_id"] for artifact in training_report["artifacts"]]

    if len(selected_groups) != len(set(selected_groups)):
        raise ValueError("Duplicate selected model group")

    if len(artifact_groups) != len(set(artifact_groups)):
        raise ValueError("Duplicate model artifact group")

    if set(selected_groups) != set(artifact_groups):
        raise ValueError("Selected groups and artifacts do not match")

    if len(artifact_groups) != training_report["selected_candidate_count"]:
        raise ValueError("Selected model count mismatch")


def validate_model_group_id(
    group_id: str,
) -> None:
    """Validate the expected model artifact directory identity."""

    if (
        not isinstance(group_id, str)
        or len(group_id) != 64
        or any(character not in "0123456789abcdef" for character in group_id)
    ):
        raise ValueError("Invalid model group identity")


def checked_artifact_path(
    root: Path,
    relative_path: str,
) -> Path:
    """Reject path traversal and symlinked artifact paths."""

    relative = Path(relative_path)

    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise ValueError("Invalid artifact relative path")

    current = root.resolve()

    for part in relative.parts:
        current = current / part

        if current.is_symlink():
            raise ValueError("Artifact symlink rejected")

    if not current.resolve().is_relative_to(root.resolve()):
        raise ValueError("Artifact path outside training directory")

    if not current.is_file():
        raise ValueError("Expected artifact file is missing")

    return current


def load_verified_candidate(
    *,
    run_directory: Path,
    artifact: dict,
    group_report: dict,
    training_report: dict,
    trust_local_models: bool,
):
    """Load an explicitly trusted and checksum-matched model."""

    if not trust_local_models:
        raise ValueError("Explicit local model trust is required")

    group_id = artifact["group_id"]

    validate_model_group_id(group_id)

    expected_prefix = f"models/{group_id}"

    expected_model_path = f"{expected_prefix}/model.joblib"

    expected_manifest_path = f"{expected_prefix}/manifest.json"

    if artifact["artifact_path"] != expected_model_path:
        raise ValueError("Unexpected model artifact path")

    if artifact["manifest_path"] != expected_manifest_path:
        raise ValueError("Unexpected manifest path")

    manifest_path = checked_artifact_path(
        run_directory,
        expected_manifest_path,
    )

    model_path = checked_artifact_path(
        run_directory,
        expected_model_path,
    )

    manifest = load_json_document(manifest_path)

    verify_document_checksum(
        manifest,
        "manifest_sha256",
    )

    if manifest["manifest_sha256"] != artifact["manifest_sha256"]:
        raise ValueError("Candidate manifest identity mismatch")

    expected_fields = {
        "manifest_version": ("landslide-candidate-manifest-1.0.0"),
        "model_purpose": ("LANDSLIDE_CLASSIFICATION"),
        "group_id": group_id,
        "group_contract": (group_report["group_contract"]),
        "model": artifact["model"],
        "feature_names": (group_report["feature_names"]),
        "class_labels": [0, 1],
        "artifact_filename": "model.joblib",
        "artifact_sha256": (artifact["artifact_sha256"]),
        "dataset_sha256": (training_report["dataset_sha256"]),
        "split_report_sha256": (training_report["split_report_sha256"]),
        "validation_result": (group_report["selected_candidate"]),
        "ml_configuration": (training_report["ml_configuration"]),
        "independent_test_completed": False,
        "production_approval": False,
    }

    for field, expected in expected_fields.items():
        if manifest.get(field) != expected:
            raise ValueError(f"Candidate manifest mismatch: {field}")

    if artifact["model"] != group_report["selected_candidate"]["model"]:
        raise ValueError("Selected model algorithm mismatch")

    runtime = {
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "joblib": joblib.__version__,
    }

    if manifest["runtime_versions"] != runtime:
        raise ValueError("Model runtime version mismatch")

    model_bytes = model_path.read_bytes()

    calculated_sha256 = hashlib.sha256(model_bytes).hexdigest()

    if calculated_sha256 != manifest["artifact_sha256"]:
        raise ValueError("Model artifact checksum mismatch")

    estimator = joblib.load(io.BytesIO(model_bytes))

    return estimator, manifest


def validate_scores(
    scores: np.ndarray,
) -> np.ndarray:
    """Validate a one-dimensional classifier score vector."""

    scores = np.asarray(
        scores,
        dtype=np.float64,
    )

    if scores.ndim != 1:
        raise ValueError("Expected one-dimensional scores")

    if not np.all(np.isfinite(scores)):
        raise ValueError("Non-finite classifier scores")

    if np.any(scores < 0.0) or np.any(scores > 1.0):
        raise ValueError("Classifier scores outside valid range")

    return scores


def scores_to_logits(
    scores: np.ndarray,
    clip: float,
) -> np.ndarray:
    """Transform bounded scores into finite log-odds."""

    if not 0.0 < clip < 0.5:
        raise ValueError("Invalid probability clipping value")

    scores = validate_scores(scores)

    clipped = np.clip(
        scores,
        clip,
        1.0 - clip,
    )

    return np.log(clipped) - np.log1p(-clipped)


def fit_sigmoid_calibrator(
    *,
    validation_labels: np.ndarray,
    validation_scores: np.ndarray,
    config: LandslideEvaluationConfig,
) -> dict:
    """Fit predefined calibration using validation data only."""

    labels = np.asarray(validation_labels)

    scores = validate_scores(validation_scores)

    if labels.ndim != 1 or len(labels) != len(scores):
        raise ValueError("Calibration label and score mismatch")

    if not set(labels.tolist()).issubset({0, 1}):
        raise ValueError("Invalid calibration labels")

    positive_count = int(np.sum(labels == 1))

    negative_count = int(np.sum(labels == 0))

    result = {
        "method": "sigmoid_logit",
        "status": "NOT_CALIBRATED",
        "calibration_partition": "VALIDATION",
        "example_count": len(labels),
        "positive_count": positive_count,
        "negative_count": negative_count,
        "unique_score_count": int(np.unique(scores).size),
        "probability_clip": (config.calibration_probability_clip),
        "coefficient": None,
        "intercept": None,
        "fitted": False,
        "independent_test_used_for_calibration": False,
    }

    if len(labels) < config.minimum_calibration_examples:
        result["status"] = "INSUFFICIENT_CALIBRATION_EXAMPLES"

        return result

    if (
        min(
            positive_count,
            negative_count,
        )
        < config.minimum_calibration_examples_per_class
    ):
        result["status"] = "INSUFFICIENT_CALIBRATION_CLASS_EXAMPLES"

        return result

    if result["unique_score_count"] < 2:
        result["status"] = "INSUFFICIENT_SCORE_VARIATION"

        return result

    features = scores_to_logits(
        scores,
        config.calibration_probability_clip,
    ).reshape(-1, 1)

    calibrator = LogisticRegression(
        max_iter=(config.calibration_max_iterations),
        random_state=config.random_state,
    )

    calibrator.fit(
        features,
        labels,
    )

    if list(calibrator.classes_) != [0, 1]:
        raise ValueError("Unexpected calibrator class order")

    coefficient = float(calibrator.coef_[0, 0])

    intercept = float(calibrator.intercept_[0])

    if not (np.isfinite(coefficient) and np.isfinite(intercept)):
        raise ValueError("Non-finite calibration parameters")

    if np.any(calibrator.n_iter_ >= config.calibration_max_iterations):
        result["status"] = "CALIBRATION_CONVERGENCE_REVIEW_REQUIRED"

        return result

    if coefficient <= 0.0:
        result["status"] = "NON_POSITIVE_CALIBRATION_SLOPE"

        return result

    result.update(
        {
            "status": "CALIBRATED",
            "coefficient": coefficient,
            "intercept": intercept,
            "fitted": True,
        }
    )

    return result


def apply_sigmoid_calibrator(
    scores: np.ndarray,
    calibration: dict,
) -> np.ndarray:
    """Apply frozen calibration parameters without model fitting."""

    if not calibration.get("fitted") or calibration.get("method") != "sigmoid_logit":
        raise ValueError("Calibration parameters unavailable")

    coefficient = float(calibration["coefficient"])

    intercept = float(calibration["intercept"])

    if not np.isfinite(coefficient) or not np.isfinite(intercept) or coefficient <= 0.0:
        raise ValueError("Invalid calibration parameters")

    logits = scores_to_logits(
        scores,
        calibration["probability_clip"],
    )

    calibrated_logits = coefficient * logits + intercept

    bounded_logits = np.clip(
        calibrated_logits,
        -700.0,
        700.0,
    )

    calibrated_scores = 1.0 / (1.0 + np.exp(-bounded_logits))

    return validate_scores(calibrated_scores)


def evaluate_test_partition(
    *,
    labels: np.ndarray,
    raw_scores: np.ndarray,
    calibration: dict,
    training_frequency: float,
    config: LandslideEvaluationConfig,
) -> dict:
    """Measure frozen raw and calibrated test predictions."""

    labels = np.asarray(labels)

    raw_scores = validate_scores(raw_scores)

    if not 0.0 <= training_frequency <= 1.0:
        raise ValueError("Invalid training event frequency")

    baseline_scores = np.full(
        len(labels),
        training_frequency,
        dtype=np.float64,
    )

    baseline_metrics = evaluate_classifier_scores(
        labels,
        baseline_scores,
    )

    raw_metrics = evaluate_classifier_scores(
        labels,
        raw_scores,
    )

    raw_improvement = calculate_brier_improvement(
        baseline_metrics["brier_score"],
        raw_metrics["brier_score"],
    )

    calibrated_scores = None

    calibrated_metrics = None

    calibrated_improvement = None

    calibrated_precision_lift = None

    reasons = []

    if len(labels) < config.minimum_test_examples:
        reasons.append("INSUFFICIENT_TEST_EXAMPLES")

    if (
        min(
            baseline_metrics["positive_count"],
            baseline_metrics["negative_count"],
        )
        < config.minimum_test_examples_per_class
    ):
        reasons.append("INSUFFICIENT_TEST_CLASS_EXAMPLES")

    if (
        raw_improvement is None
        or raw_improvement <= 0.0
        or raw_improvement < config.minimum_brier_improvement_percent
    ):
        reasons.append("RAW_MODEL_BASELINE_IMPROVEMENT_FAILED")

    raw_precision_lift = raw_metrics["average_precision"] - baseline_metrics["average_precision"]

    if raw_precision_lift < config.minimum_average_precision_lift:
        reasons.append("RAW_MODEL_AVERAGE_PRECISION_FAILED")

    if not calibration["fitted"]:
        reasons.append("CALIBRATION_UNAVAILABLE")

    else:
        calibrated_scores = apply_sigmoid_calibrator(
            raw_scores,
            calibration,
        )

        calibrated_metrics = evaluate_classifier_scores(
            labels,
            calibrated_scores,
        )

        calibrated_improvement = calculate_brier_improvement(
            baseline_metrics["brier_score"],
            calibrated_metrics["brier_score"],
        )

        calibrated_precision_lift = (
            calibrated_metrics["average_precision"] - baseline_metrics["average_precision"]
        )

        if (
            calibrated_improvement is None
            or calibrated_improvement <= 0.0
            or calibrated_improvement < config.minimum_brier_improvement_percent
        ):
            reasons.append("CALIBRATED_BASELINE_IMPROVEMENT_FAILED")

        if calibrated_precision_lift < config.minimum_average_precision_lift:
            reasons.append("CALIBRATED_AVERAGE_PRECISION_FAILED")

    return {
        "test_example_count": len(labels),
        "baseline_metrics": baseline_metrics,
        "raw_metrics": raw_metrics,
        "calibrated_metrics": calibrated_metrics,
        "raw_brier_improvement_percent": (raw_improvement),
        "calibrated_brier_improvement_percent": (calibrated_improvement),
        "raw_average_precision_lift": (raw_precision_lift),
        "calibrated_average_precision_lift": (calibrated_precision_lift),
        "calibrated_scores": (
            calibrated_scores.tolist() if calibrated_scores is not None else None
        ),
        "evaluation_policy_passed": not reasons,
        "review_reasons": reasons,
        "independent_test_evaluated": True,
        "model_reselected_using_test": False,
        "calibration_refitted_using_test": False,
        "production_approval": False,
    }


def verify_validation_predictions(
    *,
    rows: list[dict],
    scores: np.ndarray,
    group_report: dict,
    training_frequency: float,
) -> None:
    """Reproduce validation scores before independent testing."""

    recorded = group_report["selected_validation_predictions"]

    if len(recorded) != len(rows):
        raise ValueError("Validation prediction count mismatch")

    for row, score, prediction in zip(
        rows,
        scores,
        recorded,
        strict=True,
    ):
        if prediction["example_id"] != row["example_id"]:
            raise ValueError("Validation example identity mismatch")

        if prediction["candidate_label"] != row["candidate_label"]:
            raise ValueError("Validation label mismatch")

        if not np.isclose(
            prediction["raw_development_score"],
            score,
            rtol=1e-9,
            atol=1e-12,
        ):
            raise ValueError("Validation prediction reproduction failed")

        if prediction["baseline_score"] != training_frequency:
            raise ValueError("Training frequency baseline mismatch")


def evaluate_selected_group(
    *,
    estimator,
    group_report: dict,
    split_group: dict,
    examples: dict,
    config: LandslideEvaluationConfig,
) -> dict:
    """Calibrate and independently evaluate one selected group."""

    if group_report["group_contract"] != split_group["group_contract"]:
        raise ValueError("Evaluation group contract mismatch")

    feature_names = list(split_group["group_contract"]["feature_names"])

    if feature_names != group_report["feature_names"]:
        raise ValueError("Evaluation feature order mismatch")

    partitions = split_group["partitions"]

    training_ids = partitions["TRAINING"]["example_ids"]

    validation_ids = partitions["VALIDATION"]["example_ids"]

    test_ids = partitions["TEST"]["example_ids"]

    if training_ids != group_report["training_example_ids"]:
        raise ValueError("Training partition identity mismatch")

    if validation_ids != group_report["validation_example_ids"]:
        raise ValueError("Validation partition identity mismatch")

    partition_sets = [
        set(training_ids),
        set(validation_ids),
        set(test_ids),
    ]

    if (
        partition_sets[0] & partition_sets[1]
        or partition_sets[0] & partition_sets[2]
        or partition_sets[1] & partition_sets[2]
    ):
        raise ValueError("Evaluation partition overlap")

    training_rows = [examples[example_id] for example_id in training_ids]

    validation_rows = [examples[example_id] for example_id in validation_ids]

    for row in training_rows + validation_rows:
        if row["group_contract"] != split_group["group_contract"]:
            raise ValueError("Development example group mismatch")

    training_labels = build_label_vector(training_rows)

    training_frequency = float(np.mean(training_labels))

    if group_report["baseline"]["training_event_frequency"] != training_frequency:
        raise ValueError("Training baseline identity mismatch")

    validation_labels = build_label_vector(validation_rows)

    validation_scores = predict_positive_scores(
        estimator,
        build_feature_matrix(
            validation_rows,
            feature_names,
        ),
    )

    verify_validation_predictions(
        rows=validation_rows,
        scores=validation_scores,
        group_report=group_report,
        training_frequency=training_frequency,
    )

    calibration = fit_sigmoid_calibrator(
        validation_labels=validation_labels,
        validation_scores=validation_scores,
        config=config,
    )

    calibration["calibration_sha256"] = canonical_sha256(calibration)

    # The calibrator is now frozen.
    # No independent test feature or label is used above
    # to fit the calibrator.

    test_rows = [examples[example_id] for example_id in test_ids]

    for row in test_rows:
        if row["group_contract"] != split_group["group_contract"]:
            raise ValueError("Independent test group mismatch")

    test_labels = build_label_vector(test_rows)

    test_scores = predict_positive_scores(
        estimator,
        build_feature_matrix(
            test_rows,
            feature_names,
        ),
    )

    evaluation = evaluate_test_partition(
        labels=test_labels,
        raw_scores=test_scores,
        calibration=calibration,
        training_frequency=training_frequency,
        config=config,
    )

    calibrated_scores = evaluation.pop("calibrated_scores")

    predictions = []

    for index, row in enumerate(test_rows):
        prediction = {
            "example_id": row["example_id"],
            "forecast_origin": row["forecast_origin"],
            "target_at": row["target_at"],
            "candidate_label": int(test_labels[index]),
            "raw_development_score": float(test_scores[index]),
            "calibrated_development_score": (
                calibrated_scores[index] if calibrated_scores is not None else None
            ),
            "baseline_score": training_frequency,
            "incident_ids": row["incident_ids"],
            "outcome_record_ids": (row["outcome_record_ids"]),
        }

        predictions.append(prediction)

    return {
        "group_id": split_group["group_id"],
        "group_contract": (split_group["group_contract"]),
        "model": (group_report["selected_candidate"]["model"]),
        "feature_names": feature_names,
        "calibration": calibration,
        "test_partition_summary": {
            key: value for key, value in partitions["TEST"].items() if key != "example_ids"
        },
        "evaluation": evaluation,
        "test_predictions": predictions,
        "validation_predictions_reproduced": True,
        "independent_outcome_review_completed": False,
        "operational_registration_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def run_landslide_independent_evaluation(
    *,
    dataset: dict,
    split_report: dict,
    training_report_path: str | Path,
    config: LandslideEvaluationConfig,
    output_path: str | Path,
    trust_local_models: bool = False,
) -> dict:
    """Evaluate frozen development candidates."""

    training_report_path = Path(training_report_path)

    output_path = Path(output_path)

    if output_path.exists():
        raise FileExistsError("Evaluation output already exists")

    training_report = load_json_document(training_report_path)

    verify_training_report(
        dataset=dataset,
        split_report=split_report,
        training_report=training_report,
    )

    artifacts = training_report["artifacts"]

    if artifacts and not trust_local_models:
        raise ValueError("Explicit local model trust is required")

    if artifacts:
        if not output_path.parent.exists():
            raise ValueError("Evaluation output directory does not exist")

    training_groups = {group["group_id"]: group for group in training_report["groups"]}

    split_groups = {group["group_id"]: group for group in split_report["groups"]}

    examples = {row["example_id"]: row for row in dataset["examples"]}

    results = []

    for artifact in artifacts:
        group_id = artifact["group_id"]

        if group_id not in training_groups or group_id not in split_groups:
            raise ValueError("Unknown evaluation group")

        group_report = training_groups[group_id]

        split_group = split_groups[group_id]

        if not split_group["candidate_split_eligible"]:
            raise ValueError("Evaluation group is not split eligible")

        estimator, manifest = load_verified_candidate(
            run_directory=training_report_path.parent,
            artifact=artifact,
            group_report=group_report,
            training_report=training_report,
            trust_local_models=trust_local_models,
        )

        result = evaluate_selected_group(
            estimator=estimator,
            group_report=group_report,
            split_group=split_group,
            examples=examples,
            config=config,
        )

        result["artifact_sha256"] = manifest["artifact_sha256"]

        result["manifest_sha256"] = manifest["manifest_sha256"]

        result["group_evaluation_sha256"] = canonical_sha256(result)

        results.append(result)

    passed_groups = [group for group in results if group["evaluation"]["evaluation_policy_passed"]]

    calibrated_groups = [group for group in results if group["calibration"]["fitted"]]

    passed_horizons = sorted(
        {group["group_contract"]["horizon_seconds"] for group in passed_groups}
    )

    if not results:
        status = "NO_SELECTED_CANDIDATES"

    elif not passed_groups:
        status = "INDEPENDENT_EVALUATION_REVIEW_REQUIRED"

    else:
        status = "DEVELOPMENT_EVALUATION_COMPLETED"

    report = {
        "evaluation_version": EVALUATION_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "status": status,
        "source_origin": dataset["source_origin"],
        "dataset_sha256": dataset["dataset_sha256"],
        "split_report_sha256": (split_report["split_report_sha256"]),
        "parent_training_report_sha256": (training_report["training_report_sha256"]),
        "training_run_id": training_report["run_id"],
        "evaluation_policy": config.model_dump(mode="json"),
        "selected_candidate_count": len(artifacts),
        "evaluated_candidate_count": len(results),
        "calibrated_candidate_count": len(calibrated_groups),
        "evaluation_policy_passed_count": len(passed_groups),
        "research_supported_horizons_seconds": (passed_horizons),
        "maximum_research_supported_horizon_seconds": (
            max(passed_horizons) if passed_horizons else None
        ),
        "groups": results,
        "models_retrained": False,
        "model_selection_using_test_performed": False,
        "calibration_partition": "VALIDATION",
        "independent_test_used_for_calibration": False,
        "independent_test_evaluated": bool(results),
        "all_evaluated_candidates_calibrated": (
            bool(results) and len(calibrated_groups) == len(results)
        ),
        "independent_outcome_review_completed": False,
        "field_probability_calibration_verified": False,
        "operational_models_registered": False,
        "landslide_predictions_generated": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["evaluation_report_sha256"] = canonical_sha256(report)

    write_json_document(
        output_path,
        report,
    )

    return report


def main() -> None:
    """Command-line independent evaluation entry point."""

    parser = argparse.ArgumentParser(description=("Evaluate development landslide classifiers"))

    parser.add_argument(
        "--dataset",
        required=True,
    )

    parser.add_argument(
        "--split",
        required=True,
    )

    parser.add_argument(
        "--training-report",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    parser.add_argument(
        "--trust-local-models",
        action="store_true",
    )

    args = parser.parse_args()

    report = run_landslide_independent_evaluation(
        dataset=load_json_document(args.dataset),
        split_report=load_json_document(args.split),
        training_report_path=args.training_report,
        config=load_landslide_evaluation_config(args.config),
        output_path=args.output,
        trust_local_models=args.trust_local_models,
    )

    summary = {key: value for key, value in report.items() if key != "groups"}

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(f"Landslide evaluation report: {args.output}")


if __name__ == "__main__":
    main()
