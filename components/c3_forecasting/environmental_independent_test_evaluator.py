"""Independently evaluate frozen environmental forecasting strategies."""

import argparse
import gzip
import json
import math
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import joblib
import numpy as np
import sklearn

from components.c3_forecasting.environmental_baseline_evaluator import (
    EnvironmentalBaselineConfig,
    assess_baseline_coverage,
    calculate_improvement_percent,
    score_predictions,
)
from components.c3_forecasting.environmental_champion_selection import (
    group_key,
    verify_selected_artifact,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalPartition,
    load_environmental_dataset,
)
from components.c3_forecasting.environmental_dataset_splitter import (
    file_sha256,
    read_json,
    validate_checksum,
)
from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
)
from components.c3_forecasting.environmental_ml_training import (
    is_residual_model,
    nullable_float,
    predict_candidate,
)

TEST_VERSION = "environmental-independent-test-1.0.0"


def validate_frozen_selection(
    selection: dict,
    ml_report: dict,
) -> None:
    """Validate selection eligibility and previously fitted model lineage."""

    if (
        selection.get("status") != "COMPLETED"
        or selection.get("data_purpose") != "RESEARCH"
        or selection.get("test_evaluated") is not False
        or selection.get("production_approval") is not False
    ):
        raise ValueError("Frozen validation-only research selection required")

    if (
        ml_report.get("status") != "COMPLETED"
        or ml_report.get("data_purpose") != "RESEARCH"
        or ml_report.get("test_evaluated") is not False
        or ml_report.get("production_approval") is not False
    ):
        raise ValueError("Completed validation-only ML report required")

    for field in (
        "parent_dataset_sha256",
        "split_manifest_sha256",
        "baseline_report_sha256",
        "validation_prediction_sha256",
    ):
        if field not in selection or field not in ml_report or selection[field] != ml_report[field]:
            raise ValueError(f"Frozen selection identity mismatch: {field}")

    if selection["ml_configuration"] != ml_report["configuration"]:
        raise ValueError("Frozen ML configuration mismatch")

    original_groups = {group_key(group): group for group in ml_report["groups"]}

    selected_groups = {group_key(group): group for group in selection["groups"]}

    if (
        len(original_groups) != len(ml_report["groups"])
        or len(selected_groups) != len(selection["groups"])
        or set(original_groups) != set(selected_groups)
        or len(selected_groups) != selection["target_group_count"]
    ):
        raise ValueError("Incomplete or duplicate frozen selection groups")

    counts = Counter()

    for key, group in selected_groups.items():
        original = original_groups[key]

        for field in (
            "sensor_instance_id",
            "zone_id",
            "family",
            "canonical_unit",
            "horizon_seconds",
        ):
            if group[field] != original[field]:
                raise ValueError("Frozen selection group metadata mismatch")

        if (
            group.get("test_evaluated") is not False
            or group.get("production_approval") is not False
        ):
            raise ValueError("Invalid frozen group approval state")

        strategy = group["selected_strategy"]

        if group["selection_status"] == "ABSTAIN":
            if (
                strategy is not None
                or group["selected_model"] is not None
                or group["selected_artifact_path"] is not None
                or group["selected_artifact_sha256"] is not None
            ):
                raise ValueError("Abstained group contains a selected model")

            counts["ABSTAIN"] += 1

            continue

        if group["selection_status"] != "PROVISIONAL_SELECTED":
            raise ValueError("Unknown frozen selection status")

        if strategy == "BASELINE":
            if group["selected_model"] not in (
                "persistence",
                "training_median",
            ):
                raise ValueError("Unknown baseline strategy")

            if (
                group["selected_artifact_path"] is not None
                or group["selected_artifact_sha256"] is not None
            ):
                raise ValueError("Baseline must not reference an ML artifact")

            counts["BASELINE"] += 1

            continue

        if strategy != "ML":
            raise ValueError("Unknown frozen strategy")

        matches = [
            candidate
            for candidate in original["candidates"]
            if candidate["model_name"] == group["selected_model"]
        ]

        if len(matches) != 1:
            raise ValueError("Frozen model identity not found")

        candidate = matches[0]

        if (
            candidate["status"] != "FITTED"
            or candidate.get("eligible_for_independent_evaluation") is not True
            or candidate.get("production_approval") is not False
        ):
            raise ValueError("Frozen candidate was not eligible for independent evaluation")

        if (
            candidate["artifact_path"] != group["selected_artifact_path"]
            or candidate["artifact_sha256"] != group["selected_artifact_sha256"]
        ):
            raise ValueError("Frozen artifact identity mismatch")

        counts["ML"] += 1

    if (
        counts["ML"] != selection["ml_selected_groups"]
        or counts["BASELINE"] != selection["baseline_selected_groups"]
        or counts["ABSTAIN"] != selection["abstained_groups"]
        or counts["ML"] + counts["BASELINE"] != selection["provisional_selected_groups"]
    ):
        raise ValueError("Frozen strategy distribution mismatch")


def load_selected_pipeline(
    selection: dict,
    *,
    experiment_directory: Path,
    test: EnvironmentalPartition,
    parent_dataset_sha256: str,
    split_manifest_sha256: str,
    expected_configuration: dict,
    trust_local_model_artifacts: bool,
):
    """Load a trusted, checksum-verified local research pipeline."""

    if trust_local_model_artifacts is not True:
        raise PermissionError("Explicit trust of locally generated model artifacts required")

    if selection["selected_strategy"] != "ML":
        raise ValueError("Only selected ML strategies have model pipelines")

    verify_selected_artifact(
        selection,
        experiment_directory=experiment_directory,
    )

    artifact_path = experiment_directory / selection["selected_artifact_path"]

    artifact = joblib.load(artifact_path)

    if not isinstance(artifact, dict):
        raise ValueError("Invalid model artifact structure")

    if (
        artifact.get("data_purpose") != "RESEARCH"
        or artifact.get("production_approval") is not False
        or artifact.get("model_name") != selection["selected_model"]
        or artifact.get("group") != test.group.summary()
        or artifact.get("parent_dataset_sha256") != parent_dataset_sha256
        or artifact.get("split_manifest_sha256") != split_manifest_sha256
        or tuple(artifact.get("feature_names", ())) != test.feature_names
    ):
        raise ValueError("Model artifact identity mismatch")

    artifact_config = EnvironmentalMLConfig(**artifact["configuration"])

    expected_config = EnvironmentalMLConfig(**expected_configuration)

    if artifact_config != expected_config:
        raise ValueError("Model artifact configuration mismatch")

    if artifact.get("artifact_version") != expected_config.ml_version:
        raise ValueError("Model artifact version mismatch")

    if artifact.get("residual_model") != is_residual_model(selection["selected_model"]):
        raise ValueError("Model residual identity mismatch")

    if artifact.get("scikit_learn_version") != sklearn.__version__:
        raise ValueError("Scikit-learn artifact version mismatch")

    pipeline = artifact.get("pipeline")

    if not callable(getattr(pipeline, "predict", None)):
        raise ValueError("Saved pipeline cannot generate predictions")

    return pipeline


def verify_frozen_training_median(
    training: EnvironmentalPartition,
    selection: dict,
) -> float:
    """Confirm that the stored reference median uses training values."""

    if training.partition != "TRAINING":
        raise ValueError("Reference median requires training data")

    if training.sample_count == 0 or not np.isfinite(training.y).all():
        raise ValueError("Invalid reference median training evidence")

    actual_median = float(np.median(training.y))

    stored_median = selection["training_target_median"]

    if actual_median != stored_median:
        raise ValueError("Frozen training median mismatch")

    return actual_median


def verify_test_separation(
    earlier: EnvironmentalPartition,
    test: EnvironmentalPartition,
) -> None:
    """Reject overlaps with training or validation evidence."""

    if earlier.partition not in ("TRAINING", "VALIDATION") or test.partition != "TEST":
        raise ValueError("Invalid independent evaluation partitions")

    if earlier.group != test.group:
        raise ValueError("Independent evaluation group mismatch")

    if earlier.feature_names != test.feature_names:
        raise ValueError("Independent evaluation feature schema mismatch")

    if set(earlier.row_ids) & set(test.row_ids):
        raise ValueError("Independent test feature rows overlap earlier data")

    if set(earlier.actual_observation_ids) & set(test.actual_observation_ids):
        raise ValueError("Independent test actual targets overlap earlier data")

    if (
        earlier.forecast_origins
        and test.forecast_origins
        and max(earlier.forecast_origins) >= min(test.forecast_origins)
    ):
        raise ValueError("Independent test origins are not chronological")

    if (
        earlier.actual_available_timestamps
        and test.forecast_origins
        and max(earlier.actual_available_timestamps) >= min(test.forecast_origins)
    ):
        raise ValueError("Earlier target availability leaks into test period")


def score_test_predictions(
    test: EnvironmentalPartition,
    predictions: np.ndarray,
    *,
    mask: np.ndarray | None = None,
) -> dict:
    """Calculate independent test errors."""

    if test.partition != "TEST":
        raise ValueError("Independent evaluation requires TEST data")

    return score_predictions(
        test.y,
        predictions,
        actual_ids=test.actual_observation_ids,
        forecast_origins=test.forecast_origins,
        evaluation_mask=mask,
    )


def count_range_violations(
    test: EnvironmentalPartition,
    predictions: np.ndarray,
) -> int:
    """Flag basic measurement range violations without clipping."""

    finite = np.isfinite(predictions)

    if test.group.family == "soil_moisture" and test.group.canonical_unit == "fraction":
        invalid = (predictions < 0.0) | (predictions > 1.0)

    elif test.group.family == "rainfall_amount" and test.group.canonical_unit == "mm":
        invalid = predictions < 0.0

    else:
        return 0

    return int((finite & invalid).sum())


def evaluate_frozen_strategy(
    test: EnvironmentalPartition,
    *,
    selection: dict,
    predictions: np.ndarray,
    training_median: float,
    ml_config: EnvironmentalMLConfig,
    baseline_config: EnvironmentalBaselineConfig,
) -> dict:
    """Evaluate a frozen strategy without selecting a replacement."""

    if test.partition != "TEST":
        raise ValueError("Independent evaluation requires test data")

    predictions = np.asarray(
        predictions,
        dtype=np.float64,
    )

    metrics = score_test_predictions(
        test,
        predictions,
    )

    result = {
        **test.group.summary(),
        "selected_strategy": selection["selected_strategy"],
        "selected_model": selection["selected_model"],
        "selection_status": selection["selection_status"],
        "test_metrics": metrics,
        "test_status": None,
        "review_reasons": [],
        "matched_comparison": None,
        "physical_range_violation_count": 0,
        "test_evaluated": False,
        "replacement_selected": False,
        "forecast_reliability_established": False,
        "production_approval": False,
    }

    if selection["selection_status"] == "ABSTAIN":
        if not np.isnan(predictions).all():
            raise ValueError("Abstained strategy must not generate predictions")

        result["test_status"] = "ABSTAINED_BEFORE_TEST"

        result["review_reasons"] = [selection["selection_reason"]]

        return result

    if not math.isfinite(training_median):
        raise ValueError("Invalid frozen training median")

    persistence = test.persistence_predictions

    median_predictions = np.full(
        test.sample_count,
        training_median,
        dtype=np.float64,
    )

    strategy = selection["selected_strategy"]
    model_name = selection["selected_model"]

    if strategy == "BASELINE":
        expected = persistence if model_name == "persistence" else median_predictions

        if not np.array_equal(
            predictions,
            expected,
            equal_nan=True,
        ):
            raise ValueError("Frozen baseline predictions were modified")

    common_mask = (
        np.isfinite(predictions) & np.isfinite(persistence) & np.isfinite(median_predictions)
    )

    candidate_common = score_test_predictions(
        test,
        predictions,
        mask=common_mask,
    )

    persistence_common = score_test_predictions(
        test,
        persistence,
        mask=common_mask,
    )

    median_common = score_test_predictions(
        test,
        median_predictions,
        mask=common_mask,
    )

    baselines = {
        "persistence": persistence_common,
        "training_median": median_common,
    }

    available = {
        name: values["mae"] for name, values in baselines.items() if values["mae"] is not None
    }

    strongest = (
        min(
            available,
            key=available.get,
        )
        if available
        else None
    )

    strongest_mae = available[strongest] if strongest is not None else None

    improvement = calculate_improvement_percent(
        candidate_mae=candidate_common["mae"],
        reference_mae=strongest_mae,
    )

    median_on_candidate = score_test_predictions(
        test,
        median_predictions,
        mask=np.isfinite(predictions),
    )

    median_improvement = calculate_improvement_percent(
        candidate_mae=metrics["mae"],
        reference_mae=median_on_candidate["mae"],
    )

    evidence = assess_baseline_coverage(
        metrics,
        config=baseline_config,
    )

    common_evidence = assess_baseline_coverage(
        candidate_common,
        config=baseline_config,
    )

    reasons = list(evidence["reasons"])

    reasons.extend(f"MATCHED_{reason}" for reason in common_evidence["reasons"])

    if strategy == "ML":
        if (
            min(
                metrics["scored_examples"],
                metrics["unique_actual_targets"],
                metrics["unique_forecast_origins"],
                candidate_common["scored_examples"],
                candidate_common["unique_actual_targets"],
                candidate_common["unique_forecast_origins"],
            )
            < ml_config.minimum_validation_examples
        ):
            reasons.append("INSUFFICIENT_ML_TEST_EVIDENCE")

        if metrics["coverage"] < ml_config.minimum_validation_coverage:
            reasons.append("INSUFFICIENT_ML_TEST_COVERAGE")

        if candidate_common["coverage"] < ml_config.minimum_common_coverage:
            reasons.append("INSUFFICIENT_ML_MATCHED_TEST_COVERAGE")

        if improvement is None or improvement < ml_config.minimum_improvement_percent:
            reasons.append("ML_IMPROVEMENT_NOT_REPRODUCED")

        if median_improvement is None or median_improvement < 0.0:
            reasons.append("ML_UNDERPERFORMS_MEDIAN_ON_PREDICTED_TARGETS")

    elif strategy == "BASELINE":
        if (
            strongest_mae is not None
            and candidate_common["mae"] is not None
            and candidate_common["mae"] > strongest_mae
            and not math.isclose(
                candidate_common["mae"],
                strongest_mae,
                rel_tol=1e-12,
                abs_tol=1e-15,
            )
        ):
            reasons.append("SELECTED_BASELINE_UNDERPERFORMS_ALTERNATIVE")

    else:
        raise ValueError("Unknown independent evaluation strategy")

    violations = count_range_violations(
        test,
        predictions,
    )

    if violations:
        reasons.append("PREDICTIONS_OUTSIDE_BASIC_MEASUREMENT_RANGE")

    result.update(
        {
            "test_evaluated": True,
            "test_status": ("REVIEW_REQUIRED" if reasons else "MEETS_RESEARCH_TEST_SCREEN"),
            "review_reasons": sorted(set(reasons)),
            "physical_range_violation_count": (violations),
            "matched_comparison": {
                "selected_strategy_metrics": (candidate_common),
                "persistence": persistence_common,
                "training_median": median_common,
                "strongest_baseline": strongest,
                "strongest_baseline_mae": strongest_mae,
                "matched_improvement_percent": (improvement),
            },
            "improvement_over_median_on_predicted_targets": (median_improvement),
        }
    )

    return result


def write_test_predictions(
    handle,
    *,
    test: EnvironmentalPartition,
    selection: dict,
    predictions: np.ndarray,
) -> None:
    """Preserve independent prediction and actual evidence."""

    for index in range(test.sample_count):
        predicted = nullable_float(predictions[index])

        actual = float(test.y[index])

        record = {
            **test.group.summary(),
            "partition": "TEST",
            "selected_strategy": (selection["selected_strategy"]),
            "selected_model": (selection["selected_model"]),
            "row_id": test.row_ids[index],
            "forecast_origin": (test.forecast_origins[index].isoformat()),
            "target_at": (test.target_timestamps[index].isoformat()),
            "actual_available_at": (test.actual_available_timestamps[index].isoformat()),
            "actual_observation_id": (test.actual_observation_ids[index]),
            "actual_value": actual,
            "predicted_value": predicted,
            "prediction_error": (predicted - actual if predicted is not None else None),
            "persistence_prediction": nullable_float(test.persistence_predictions[index]),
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


def run_independent_environmental_test(
    *,
    dataset_directory: str | Path,
    split_directory: str | Path,
    experiment_directory: str | Path,
    selection_report_path: str | Path,
    selection_sha256: str,
    output_directory: str | Path,
    acknowledge_independent_test: bool = False,
    trust_local_model_artifacts: bool = False,
) -> Path:
    """Evaluate frozen champions on the previously reserved test data."""

    if acknowledge_independent_test is not True:
        raise PermissionError("Independent test acknowledgement required")

    if trust_local_model_artifacts is not True:
        raise PermissionError("Local model artifact trust acknowledgement required")

    experiment_directory = Path(experiment_directory)

    selection_report_path = Path(selection_report_path)

    output_directory = Path(output_directory)

    if output_directory.exists():
        raise FileExistsError("Independent evaluation output already exists")

    validate_checksum(
        selection_report_path,
        selection_sha256,
    )

    selection = read_json(selection_report_path)

    ml_report_path = experiment_directory / "environmental_ml_report.json"

    validate_checksum(
        ml_report_path,
        selection["ml_report_sha256"],
    )

    ml_report = read_json(ml_report_path)

    validate_frozen_selection(
        selection,
        ml_report,
    )

    for frozen_group in selection["groups"]:
        verify_selected_artifact(
            frozen_group,
            experiment_directory=experiment_directory,
        )

    ml_config = EnvironmentalMLConfig(**selection["ml_configuration"])

    baseline_config = EnvironmentalBaselineConfig(**selection["baseline_configuration"])

    dataset = load_environmental_dataset(
        dataset_directory=dataset_directory,
        split_directory=split_directory,
        include_test=True,
    )

    if not dataset.test_access_enabled:
        raise ValueError("Independent test access was not enabled")

    if (
        dataset.parent_dataset_sha256 != selection["parent_dataset_sha256"]
        or dataset.split_manifest_sha256 != selection["split_manifest_sha256"]
        or dataset.feature_count != ml_report["feature_count"]
    ):
        raise ValueError("Independent test dataset identity mismatch")

    selections = {group_key(group): group for group in selection["groups"]}

    if set(selections) != {group.key for group in dataset.groups}:
        raise ValueError("Incomplete independent evaluation group set")

    expected_test_examples = dataset.summary()["decision_counts"]["TEST"]

    status_counts = Counter()

    group_reports = []

    total_targets = 0
    total_scored = 0
    total_abstained_targets = 0

    output_directory.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with TemporaryDirectory(
        dir=output_directory.parent,
        prefix=".environmental_test_",
    ) as temporary_directory:
        run_directory = Path(temporary_directory) / output_directory.name

        run_directory.mkdir()

        predictions_path = run_directory / "independent_test_predictions.jsonl.gz"

        with gzip.open(
            predictions_path,
            "wt",
            encoding="utf-8",
        ) as handle:
            for index, group in enumerate(
                dataset.groups,
                start=1,
            ):
                frozen = selections[group.key]

                print(
                    f"[{index}/{dataset.group_count}] "
                    f"{group.sensor_instance_id} "
                    f"{group.horizon_seconds}s "
                    f"{frozen['selected_model']}",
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

                test = dataset.get_partition(
                    sensor_instance_id=group.sensor_instance_id,
                    horizon_seconds=group.horizon_seconds,
                    partition="TEST",
                )

                for field, value in group.summary().items():
                    if frozen[field] != value:
                        raise ValueError("Frozen group metadata mismatch")

                verify_test_separation(
                    training,
                    test,
                )

                verify_test_separation(
                    validation,
                    test,
                )

                if frozen["selection_status"] == "ABSTAIN":
                    predictions = np.full(
                        test.sample_count,
                        np.nan,
                        dtype=np.float64,
                    )

                    training_median = 0.0

                    total_abstained_targets += test.sample_count

                else:
                    training_median = verify_frozen_training_median(
                        training,
                        frozen,
                    )

                    if frozen["selected_strategy"] == "ML":
                        pipeline = load_selected_pipeline(
                            frozen,
                            experiment_directory=experiment_directory,
                            test=test,
                            parent_dataset_sha256=(dataset.parent_dataset_sha256),
                            split_manifest_sha256=(dataset.split_manifest_sha256),
                            expected_configuration=(selection["ml_configuration"]),
                            trust_local_model_artifacts=(trust_local_model_artifacts),
                        )

                        predictions = predict_candidate(
                            pipeline,
                            test,
                            model_name=frozen["selected_model"],
                        )

                    elif frozen["selected_model"] == "persistence":
                        predictions = test.persistence_predictions.copy()

                    elif frozen["selected_model"] == "training_median":
                        predictions = np.full(
                            test.sample_count,
                            training_median,
                            dtype=np.float64,
                        )

                    else:
                        raise ValueError("Unknown frozen forecasting method")

                report = evaluate_frozen_strategy(
                    test,
                    selection=frozen,
                    predictions=predictions,
                    training_median=training_median,
                    ml_config=ml_config,
                    baseline_config=baseline_config,
                )

                group_reports.append(report)

                status_counts[report["test_status"]] += 1

                total_targets += test.sample_count

                total_scored += report["test_metrics"]["scored_examples"]

                write_test_predictions(
                    handle,
                    test=test,
                    selection=frozen,
                    predictions=predictions,
                )

                print(
                    f"  {report['test_status']}; MAE={report['test_metrics']['mae']}",
                    flush=True,
                )

        if total_targets != expected_test_examples:
            raise ValueError("Independent test target count mismatch")

        report = {
            "test_version": TEST_VERSION,
            "created_at": datetime.now(UTC).isoformat(),
            "status": "COMPLETED",
            "data_purpose": "RESEARCH",
            "assessment_context": "RETROSPECTIVE",
            "parent_dataset_sha256": (dataset.parent_dataset_sha256),
            "split_manifest_sha256": (dataset.split_manifest_sha256),
            "selection_report_sha256": (selection_sha256.lower()),
            "ml_report_sha256": selection["ml_report_sha256"],
            "boundaries": dataset.boundary_summary,
            "target_group_count": dataset.group_count,
            "total_test_targets": total_targets,
            "scored_test_predictions": total_scored,
            "unscored_test_targets": (total_targets - total_scored),
            "abstained_test_targets": (total_abstained_targets),
            "overall_test_coverage": (total_scored / total_targets if total_targets else 0.0),
            "selected_strategy_test_coverage": (
                total_scored / (total_targets - total_abstained_targets)
                if total_targets > total_abstained_targets
                else 0.0
            ),
            "groups_meeting_research_test_screen": (status_counts["MEETS_RESEARCH_TEST_SCREEN"]),
            "review_required_groups": (status_counts["REVIEW_REQUIRED"]),
            "abstained_groups": (status_counts["ABSTAINED_BEFORE_TEST"]),
            "test_prediction_file": (predictions_path.name),
            "test_prediction_sha256": (file_sha256(predictions_path)),
            "groups": group_reports,
            "test_evaluated": True,
            "models_retrained": False,
            "replacement_models_selected": False,
            "forecast_reliability_established": False,
            "landslide_event_labels_included": False,
            "production_approval": False,
        }

        report_path = run_directory / "environmental_independent_test_report.json"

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

    print(f"Independent evaluation: {output_directory}")

    return output_directory


def main() -> None:
    """Evaluate previously frozen forecasting strategies."""

    parser = argparse.ArgumentParser(
        description=("Run independent environmental forecasting evaluation")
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
        "--experiment-directory",
        required=True,
    )

    parser.add_argument(
        "--selection-report",
        required=True,
    )

    parser.add_argument(
        "--selection-sha256",
        required=True,
    )

    parser.add_argument(
        "--output-directory",
        required=True,
    )

    parser.add_argument(
        "--acknowledge-independent-test",
        action="store_true",
    )

    parser.add_argument(
        "--trust-local-model-artifacts",
        action="store_true",
    )

    args = parser.parse_args()

    run_independent_environmental_test(
        dataset_directory=args.dataset_directory,
        split_directory=args.split_directory,
        experiment_directory=args.experiment_directory,
        selection_report_path=args.selection_report,
        selection_sha256=args.selection_sha256,
        output_directory=args.output_directory,
        acknowledge_independent_test=(args.acknowledge_independent_test),
        trust_local_model_artifacts=(args.trust_local_model_artifacts),
    )


if __name__ == "__main__":
    main()
