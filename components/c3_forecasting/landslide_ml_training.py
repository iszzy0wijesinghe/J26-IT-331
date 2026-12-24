"""Development-only landslide classification model training."""

import argparse
import hashlib
import inspect
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

import joblib
import numpy as np
import sklearn
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
    RandomForestClassifier,
)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    log_loss,
    roc_auc_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from components.c3_forecasting.landslide_dataset_splitter import (
    LandslideSplitPolicy,
    build_landslide_split_report,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

TRAINING_VERSION = "landslide-ml-training-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "landslide_ml_config.json"

DEFAULT_OUTPUT_ROOT = Path("model_storage/c3/candidates/landslide")

CandidateModel = Literal[
    "logistic_regression",
    "random_forest",
    "hist_gradient_boosting",
]


class LandslideMLConfig(BaseModel):
    """Configurable development classification policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        allow_inf_nan=False,
    )

    ml_version: str = "landslide-ml-1.0.0"

    random_state: int = Field(
        default=42,
        ge=0,
        le=4294967295,
    )

    candidate_models: tuple[CandidateModel, ...] = (
        "logistic_regression",
        "random_forest",
        "hist_gradient_boosting",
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

    logistic_regression_c: float = Field(
        default=1.0,
        gt=0.0,
    )

    logistic_regression_max_iterations: int = Field(
        default=1000,
        ge=1,
    )

    random_forest_estimators: int = Field(
        default=100,
        ge=1,
    )

    random_forest_max_depth: int = Field(
        default=8,
        ge=1,
    )

    random_forest_min_samples_leaf: int = Field(
        default=5,
        ge=1,
    )

    random_forest_jobs: int = Field(
        default=2,
        ge=1,
    )

    gradient_boosting_iterations: int = Field(
        default=100,
        ge=1,
    )

    gradient_boosting_learning_rate: float = Field(
        default=0.05,
        gt=0.0,
        le=1.0,
    )

    gradient_boosting_max_leaf_nodes: int = Field(
        default=15,
        ge=2,
    )

    gradient_boosting_min_samples_leaf: int = Field(
        default=20,
        ge=1,
    )

    @field_validator("candidate_models")
    @classmethod
    def validate_candidate_models(
        cls,
        value: tuple[str, ...],
    ) -> tuple[str, ...]:
        """Reject empty or duplicated candidate lists."""

        if not value:
            raise ValueError("At least one candidate model is required")

        if len(set(value)) != len(value):
            raise ValueError("Duplicate candidate models are not allowed")

        return value


def load_landslide_ml_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> LandslideMLConfig:
    """Load classification configuration from JSON."""

    document = json.loads(Path(path).read_text(encoding="utf-8-sig"))

    return LandslideMLConfig.model_validate(document)


def load_json_document(
    path: str | Path,
) -> dict:
    """Load an expected JSON object."""

    document = json.loads(Path(path).read_text(encoding="utf-8-sig"))

    if not isinstance(document, dict):
        raise ValueError("Expected a JSON object")

    return document


def write_json_document(
    path: Path,
    document: dict,
) -> None:
    """Write a new development report."""

    with path.open(
        "x",
        encoding="utf-8",
    ) as file:
        json.dump(
            document,
            file,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )

        file.write("\n")


def file_sha256(
    path: Path,
) -> str:
    """Calculate a file checksum."""

    with path.open("rb") as file:
        return hashlib.file_digest(
            file,
            "sha256",
        ).hexdigest()


def verify_training_documents(
    *,
    dataset: dict,
    split_report: dict,
) -> None:
    """Rebuild the chronological split before training."""

    if split_report.get("parent_dataset_sha256") != dataset.get("dataset_sha256"):
        raise ValueError("Dataset and split identity mismatch")

    policy = LandslideSplitPolicy.model_validate(split_report["split_policy"])

    reconstructed_report = build_landslide_split_report(
        dataset=dataset,
        policy=policy,
    )

    if reconstructed_report != split_report:
        raise ValueError("Chronological split verification failed")


def build_feature_matrix(
    rows: list[dict],
    feature_names: list[str],
) -> np.ndarray:
    """Build a numeric matrix in the defined feature order."""

    if not feature_names:
        raise ValueError("Feature list cannot be empty")

    if len(feature_names) != len(set(feature_names)):
        raise ValueError("Duplicate feature names")

    matrix = []

    for row in rows:
        features = row["features"]

        values = []

        for name in feature_names:
            if name not in features:
                raise ValueError(f"Missing expected feature: {name}")

            value = features[name]

            if value is None:
                values.append(np.nan)

                continue

            if isinstance(value, bool) or not isinstance(
                value,
                (int, float),
            ):
                raise ValueError(f"Invalid numeric feature: {name}")

            number = float(value)

            if not np.isfinite(number):
                raise ValueError(f"Non-finite feature: {name}")

            values.append(number)

        matrix.append(values)

    return np.asarray(
        matrix,
        dtype=np.float64,
    ).reshape(
        len(rows),
        len(feature_names),
    )


def build_label_vector(
    rows: list[dict],
) -> np.ndarray:
    """Read explicitly established candidate labels."""

    labels = []

    for row in rows:
        value = row["candidate_label"]

        if type(value) is not int or value not in (0, 1):
            raise ValueError("Expected a binary candidate label")

        labels.append(value)

    return np.asarray(
        labels,
        dtype=np.int64,
    )


def make_estimator(
    model_name: str,
    config: LandslideMLConfig,
) -> Pipeline:
    """Build a fresh estimator for one candidate."""

    if model_name == "logistic_regression":
        parameters = {
            "max_iter": (config.logistic_regression_max_iterations),
            "random_state": config.random_state,
        }

        supported_parameters = inspect.signature(LogisticRegression).parameters

        if "alpha" in supported_parameters:
            parameters["alpha"] = 1.0 / config.logistic_regression_c
        else:
            parameters["C"] = config.logistic_regression_c

        return Pipeline(
            steps=[
                (
                    "imputer",
                    SimpleImputer(
                        strategy="median",
                        keep_empty_features=True,
                    ),
                ),
                (
                    "scaler",
                    StandardScaler(),
                ),
                (
                    "classifier",
                    LogisticRegression(**parameters),
                ),
            ]
        )

    if model_name == "random_forest":
        return Pipeline(
            steps=[
                (
                    "imputer",
                    SimpleImputer(
                        strategy="median",
                        keep_empty_features=True,
                    ),
                ),
                (
                    "classifier",
                    RandomForestClassifier(
                        n_estimators=(config.random_forest_estimators),
                        max_depth=(config.random_forest_max_depth),
                        min_samples_leaf=(config.random_forest_min_samples_leaf),
                        n_jobs=config.random_forest_jobs,
                        random_state=config.random_state,
                    ),
                ),
            ]
        )

    if model_name == "hist_gradient_boosting":
        return Pipeline(
            steps=[
                (
                    "classifier",
                    HistGradientBoostingClassifier(
                        max_iter=(config.gradient_boosting_iterations),
                        learning_rate=(config.gradient_boosting_learning_rate),
                        max_leaf_nodes=(config.gradient_boosting_max_leaf_nodes),
                        min_samples_leaf=(config.gradient_boosting_min_samples_leaf),
                        early_stopping=False,
                        random_state=config.random_state,
                    ),
                ),
            ]
        )

    raise ValueError(f"Unsupported model: {model_name}")


def predict_positive_scores(
    estimator: Pipeline,
    feature_matrix: np.ndarray,
) -> np.ndarray:
    """Extract the positive-class development scores."""

    classes = list(estimator.classes_)

    if classes != [0, 1]:
        raise ValueError("Unexpected classifier class order")

    probabilities = np.asarray(
        estimator.predict_proba(feature_matrix),
        dtype=np.float64,
    )

    if probabilities.shape != (
        len(feature_matrix),
        2,
    ):
        raise ValueError("Unexpected classifier output shape")

    scores = probabilities[:, 1]

    if not np.all(np.isfinite(scores)):
        raise ValueError("Non-finite classifier output")

    if np.any(scores < 0.0) or np.any(scores > 1.0):
        raise ValueError("Classifier scores outside valid range")

    return scores


def evaluate_classifier_scores(
    labels: np.ndarray,
    scores: np.ndarray,
) -> dict:
    """Evaluate binary development scores."""

    labels = np.asarray(labels)

    scores = np.asarray(
        scores,
        dtype=np.float64,
    )

    if labels.ndim != 1 or scores.ndim != 1:
        raise ValueError("Labels and scores must be one-dimensional")

    if len(labels) == 0:
        raise ValueError("Evaluation requires observations")

    if len(labels) != len(scores):
        raise ValueError("Label and score length mismatch")

    if set(labels.tolist()) != {0, 1}:
        raise ValueError("Evaluation requires both classes")

    if not np.all(np.isfinite(scores)):
        raise ValueError("Non-finite evaluation scores")

    if np.any(scores < 0.0) or np.any(scores > 1.0):
        raise ValueError("Invalid evaluation score range")

    return {
        "example_count": int(len(labels)),
        "positive_count": int(np.sum(labels == 1)),
        "negative_count": int(np.sum(labels == 0)),
        "event_frequency": float(np.mean(labels)),
        "brier_score": float(
            brier_score_loss(
                labels,
                scores,
            )
        ),
        "log_loss": float(
            log_loss(
                labels,
                scores,
                labels=[0, 1],
            )
        ),
        "average_precision": float(
            average_precision_score(
                labels,
                scores,
            )
        ),
        "roc_auc": float(
            roc_auc_score(
                labels,
                scores,
            )
        ),
        "mean_predicted_score": float(np.mean(scores)),
    }


def calculate_brier_improvement(
    baseline_brier: float,
    candidate_brier: float,
) -> float | None:
    """Calculate relative improvement over baseline."""

    if (
        not np.isfinite(baseline_brier)
        or not np.isfinite(candidate_brier)
        or baseline_brier < 0.0
        or candidate_brier < 0.0
    ):
        raise ValueError("Invalid Brier score")

    if baseline_brier == 0.0:
        return None

    return float((baseline_brier - candidate_brier) / baseline_brier * 100.0)


def determine_candidate_eligibility(
    *,
    candidate_metrics: dict,
    baseline_metrics: dict,
    config: LandslideMLConfig,
) -> dict:
    """Check improvement against the development baseline."""

    improvement = calculate_brier_improvement(
        baseline_metrics["brier_score"],
        candidate_metrics["brier_score"],
    )

    average_precision_lift = (
        candidate_metrics["average_precision"] - baseline_metrics["average_precision"]
    )

    reasons = []

    if improvement is None:
        reasons.append("BASELINE_BRIER_IS_ZERO")

    elif improvement <= 0.0 or improvement < config.minimum_brier_improvement_percent:
        reasons.append("INSUFFICIENT_BRIER_IMPROVEMENT")

    if average_precision_lift < config.minimum_average_precision_lift:
        reasons.append("INSUFFICIENT_AVERAGE_PRECISION_LIFT")

    return {
        "brier_improvement_percent": improvement,
        "average_precision_lift": float(average_precision_lift),
        "eligible_for_selection": not reasons,
        "rejection_reasons": reasons,
    }


def candidate_rank(
    candidate: dict,
) -> tuple:
    """Rank candidates deterministically using validation only."""

    metrics = candidate["validation_metrics"]

    return (
        metrics["brier_score"],
        -metrics["average_precision"],
        metrics["log_loss"],
        candidate["model"],
    )


def train_classification_group(
    *,
    training_rows: list[dict],
    validation_rows: list[dict],
    feature_names: list[str],
    config: LandslideMLConfig,
) -> tuple[dict, Pipeline | None]:
    """Fit and compare models without using test examples."""

    training_ids = [row["example_id"] for row in training_rows]

    validation_ids = [row["example_id"] for row in validation_rows]

    if len(training_ids) != len(set(training_ids)):
        raise ValueError("Duplicate training example")

    if len(validation_ids) != len(set(validation_ids)):
        raise ValueError("Duplicate validation example")

    if set(training_ids).intersection(validation_ids):
        raise ValueError("Training and validation examples overlap")

    training_matrix = build_feature_matrix(
        training_rows,
        feature_names,
    )

    validation_matrix = build_feature_matrix(
        validation_rows,
        feature_names,
    )

    training_labels = build_label_vector(training_rows)

    validation_labels = build_label_vector(validation_rows)

    if set(training_labels.tolist()) != {0, 1}:
        raise ValueError("Training requires both classes")

    if set(validation_labels.tolist()) != {0, 1}:
        raise ValueError("Validation requires both classes")

    report = {
        "status": "NOT_TRAINED",
        "feature_names": list(feature_names),
        "feature_count": len(feature_names),
        "training_example_count": len(training_rows),
        "validation_example_count": len(validation_rows),
        "training_positive_count": int(np.sum(training_labels == 1)),
        "training_negative_count": int(np.sum(training_labels == 0)),
        "training_missing_value_count": int(np.isnan(training_matrix).sum()),
        "validation_missing_value_count": int(np.isnan(validation_matrix).sum()),
        "baseline": None,
        "candidates": [],
        "selected_candidate": None,
        "selected_validation_predictions": [],
        "independent_test_used_for_training": False,
        "independent_test_used_for_selection": False,
        "probability_calibration_completed": False,
        "production_approval": False,
    }

    if not np.any(np.isfinite(training_matrix)):
        report["status"] = "NO_AVAILABLE_TRAINING_FEATURES"

        return report, None

    training_event_frequency = float(np.mean(training_labels))

    baseline_scores = np.full(
        len(validation_labels),
        training_event_frequency,
        dtype=np.float64,
    )

    baseline_metrics = evaluate_classifier_scores(
        validation_labels,
        baseline_scores,
    )

    report["baseline"] = {
        "model": "historical_event_frequency",
        "training_event_frequency": (training_event_frequency),
        "validation_metrics": baseline_metrics,
        "calibrated_hazard_probability": False,
    }

    selected_estimator = None

    selected_result = None

    selected_scores = None

    for model_name in config.candidate_models:
        estimator = make_estimator(
            model_name,
            config,
        )

        estimator.fit(
            training_matrix,
            training_labels,
        )

        scores = predict_positive_scores(
            estimator,
            validation_matrix,
        )

        metrics = evaluate_classifier_scores(
            validation_labels,
            scores,
        )

        eligibility = determine_candidate_eligibility(
            candidate_metrics=metrics,
            baseline_metrics=baseline_metrics,
            config=config,
        )

        candidate = {
            "model": model_name,
            "training_completed": True,
            "validation_metrics": metrics,
            **eligibility,
        }

        report["candidates"].append(candidate)

        if not candidate["eligible_for_selection"]:
            continue

        if selected_result is None or candidate_rank(candidate) < candidate_rank(selected_result):
            selected_result = candidate

            selected_estimator = estimator

            selected_scores = scores

    if selected_result is None:
        report["status"] = "NO_VALIDATION_ELIGIBLE_CANDIDATE"

        return report, None

    report["status"] = "DEVELOPMENT_CANDIDATE_SELECTED"

    report["selected_candidate"] = dict(selected_result)

    report["selected_validation_predictions"] = [
        {
            "example_id": row["example_id"],
            "candidate_label": int(label),
            "raw_development_score": float(score),
            "baseline_score": training_event_frequency,
        }
        for row, label, score in zip(
            validation_rows,
            validation_labels,
            selected_scores,
            strict=True,
        )
    ]

    return report, selected_estimator


def save_candidate_artifact(
    *,
    run_directory: Path,
    group: dict,
    group_report: dict,
    estimator: Pipeline,
    dataset_sha256: str,
    split_report_sha256: str,
    config: LandslideMLConfig,
) -> dict:
    """Persist a selected development model and its manifest."""

    group_id = group["group_id"]

    if (
        not isinstance(group_id, str)
        or len(group_id) != 64
        or any(character not in "0123456789abcdef" for character in group_id)
    ):
        raise ValueError("Invalid model group identity")

    artifact_directory = run_directory / "models" / group_id

    artifact_directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    artifact_path = artifact_directory / "model.joblib"

    joblib.dump(
        estimator,
        artifact_path,
        compress=3,
    )

    manifest = {
        "manifest_version": ("landslide-candidate-manifest-1.0.0"),
        "model_purpose": "LANDSLIDE_CLASSIFICATION",
        "group_id": group_id,
        "group_contract": group["group_contract"],
        "model": (group_report["selected_candidate"]["model"]),
        "feature_names": (group_report["feature_names"]),
        "class_labels": [0, 1],
        "artifact_filename": artifact_path.name,
        "artifact_sha256": file_sha256(artifact_path),
        "dataset_sha256": dataset_sha256,
        "split_report_sha256": split_report_sha256,
        "ml_configuration": config.model_dump(mode="json"),
        "validation_result": (group_report["selected_candidate"]),
        "runtime_versions": {
            "numpy": np.__version__,
            "scikit_learn": sklearn.__version__,
            "joblib": joblib.__version__,
        },
        "independent_outcome_review_completed": False,
        "independent_test_completed": False,
        "probability_calibration_completed": False,
        "operational_model_registered": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    manifest["manifest_sha256"] = canonical_sha256(manifest)

    manifest_path = artifact_directory / "manifest.json"

    write_json_document(
        manifest_path,
        manifest,
    )

    return {
        "group_id": group_id,
        "model": manifest["model"],
        "artifact_path": (artifact_path.relative_to(run_directory).as_posix()),
        "artifact_sha256": (manifest["artifact_sha256"]),
        "manifest_path": (manifest_path.relative_to(run_directory).as_posix()),
        "manifest_sha256": (manifest["manifest_sha256"]),
        "independent_test_completed": False,
        "production_approval": False,
    }


def run_landslide_training(
    *,
    dataset: dict,
    split_report: dict,
    config: LandslideMLConfig,
    output_root: str | Path = DEFAULT_OUTPUT_ROOT,
    acknowledge_development_training: bool = False,
    confirmed_dataset_sha256: str | None = None,
) -> tuple[dict, Path]:
    """Train eligible development classification groups."""

    if not acknowledge_development_training:
        raise ValueError("Explicit development training acknowledgement is required")

    verify_training_documents(
        dataset=dataset,
        split_report=split_report,
    )

    eligible_groups = [
        group for group in split_report["groups"] if group["candidate_split_eligible"]
    ]

    if eligible_groups and confirmed_dataset_sha256 != dataset["dataset_sha256"]:
        raise ValueError("Exact dataset checksum confirmation is required")

    created_at = datetime.now(UTC)

    run_id = "landslide_training_" + created_at.strftime("%Y%m%d_%H%M%S_%f") + "_" + uuid4().hex[:8]

    run_directory = Path(output_root) / run_id

    run_directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    development_example_ids = set()

    for group in eligible_groups:
        for partition in (
            "TRAINING",
            "VALIDATION",
        ):
            development_example_ids.update(group["partitions"][partition]["example_ids"])

    examples = {
        row["example_id"]: row
        for row in dataset["examples"]
        if row["example_id"] in development_example_ids
    }

    group_reports = []

    artifacts = []

    for group in eligible_groups:
        group_id = group["group_id"]

        contract = group["group_contract"]

        feature_names = list(contract["feature_names"])

        training_ids = group["partitions"]["TRAINING"]["example_ids"]

        validation_ids = group["partitions"]["VALIDATION"]["example_ids"]

        training_rows = [examples[example_id] for example_id in training_ids]

        validation_rows = [examples[example_id] for example_id in validation_ids]

        for row in training_rows + validation_rows:
            if row["group_id"] != group_id:
                raise ValueError("Classification group identity mismatch")

            if row["group_contract"] != contract:
                raise ValueError("Classification group contract mismatch")

        group_report, estimator = train_classification_group(
            training_rows=training_rows,
            validation_rows=validation_rows,
            feature_names=feature_names,
            config=config,
        )

        group_report["group_id"] = group_id

        group_report["group_contract"] = contract

        group_report["training_example_ids"] = list(training_ids)

        group_report["validation_example_ids"] = list(validation_ids)

        group_reports.append(group_report)

        if estimator is None:
            continue

        artifact = save_candidate_artifact(
            run_directory=run_directory,
            group=group,
            group_report=group_report,
            estimator=estimator,
            dataset_sha256=dataset["dataset_sha256"],
            split_report_sha256=(split_report["split_report_sha256"]),
            config=config,
        )

        artifacts.append(artifact)

    trained_candidate_count = sum(len(group["candidates"]) for group in group_reports)

    selected_candidate_count = len(artifacts)

    selected_horizons = sorted(
        {
            group["group_contract"]["horizon_seconds"]
            for group in group_reports
            if group["selected_candidate"] is not None
        }
    )

    if not eligible_groups:
        status = "NO_ELIGIBLE_TRAINING_GROUPS"

    elif not selected_candidate_count:
        status = "NO_VALIDATION_ELIGIBLE_CANDIDATES"

    else:
        status = "DEVELOPMENT_CANDIDATES_SELECTED"

    report = {
        "training_version": TRAINING_VERSION,
        "run_id": run_id,
        "created_at": created_at.isoformat(),
        "status": status,
        "source_origin": dataset["source_origin"],
        "dataset_sha256": dataset["dataset_sha256"],
        "split_report_sha256": (split_report["split_report_sha256"]),
        "ml_configuration": config.model_dump(mode="json"),
        "runtime_versions": {
            "numpy": np.__version__,
            "scikit_learn": sklearn.__version__,
            "joblib": joblib.__version__,
        },
        "input_example_count": len(dataset["examples"]),
        "eligible_group_count": len(eligible_groups),
        "trained_candidate_count": (trained_candidate_count),
        "selected_candidate_count": (selected_candidate_count),
        "selected_candidate_horizons_seconds": (selected_horizons),
        "groups": group_reports,
        "artifacts": artifacts,
        "development_training_requested": True,
        "development_training_only": True,
        "models_trained": (trained_candidate_count > 0),
        "models_saved": (selected_candidate_count > 0),
        "historical_outcomes_independently_reviewed": False,
        "independent_test_used_for_training": False,
        "independent_test_used_for_selection": False,
        "independent_test_evaluated": False,
        "probability_calibration_completed": False,
        "operational_models_registered": False,
        "landslide_predictions_generated": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["training_report_sha256"] = canonical_sha256(report)

    report_path = run_directory / "training_report.json"

    write_json_document(
        report_path,
        report,
    )

    return report, report_path


def main() -> None:
    """Command-line development training entry point."""

    parser = argparse.ArgumentParser(description=("Train development-only landslide classifiers"))

    parser.add_argument(
        "--dataset",
        required=True,
    )

    parser.add_argument(
        "--split",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
    )

    parser.add_argument(
        "--output-root",
        default=str(DEFAULT_OUTPUT_ROOT),
    )

    parser.add_argument(
        "--confirm-dataset-sha256",
        default=None,
    )

    parser.add_argument(
        "--acknowledge-development-training",
        action="store_true",
    )

    args = parser.parse_args()

    dataset = load_json_document(args.dataset)

    split_report = load_json_document(args.split)

    config = load_landslide_ml_config(args.config)

    report, report_path = run_landslide_training(
        dataset=dataset,
        split_report=split_report,
        config=config,
        output_root=args.output_root,
        acknowledge_development_training=(args.acknowledge_development_training),
        confirmed_dataset_sha256=(args.confirm_dataset_sha256),
    )

    summary = {
        key: value
        for key, value in report.items()
        if key
        not in (
            "groups",
            "artifacts",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(f"Landslide training report: {report_path}")


if __name__ == "__main__":
    main()
