"""Select provisional environmental forecasting strategies."""

import argparse
import json
import math
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

import numpy as np

from components.c3_forecasting.environmental_baseline_evaluator import (
    EnvironmentalBaselineConfig,
    assess_baseline_coverage,
    calculate_improvement_percent,
    score_predictions,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalPartition,
    load_environmental_dataset,
)
from components.c3_forecasting.environmental_dataset_splitter import (
    file_sha256,
    parse_timestamp,
    read_json,
    read_jsonl,
    validate_checksum,
)
from components.c3_forecasting.environmental_ml_config import (
    EnvironmentalMLConfig,
)
from components.c3_forecasting.environmental_ml_training import (
    evaluate_candidate,
    verify_baseline_report,
    verify_training_pair,
)

SELECTION_VERSION = "environmental-champion-selection-1.0.0"


def group_key(record: dict) -> tuple[str, int]:
    """Return a sensor-horizon identity."""

    return (
        record["sensor_instance_id"],
        record["horizon_seconds"],
    )


def score_partition(
    partition: EnvironmentalPartition,
    predictions: np.ndarray,
    *,
    mask: np.ndarray | None = None,
) -> dict:
    """Score predictions against verified validation targets."""

    if partition.partition != "VALIDATION":
        raise ValueError("Selection must use validation data only")

    return score_predictions(
        partition.y,
        predictions,
        actual_ids=partition.actual_observation_ids,
        forecast_origins=partition.forecast_origins,
        evaluation_mask=mask,
    )


def parse_optional_prediction(value) -> float:
    """Convert a nullable saved prediction into a numeric array value."""

    if value is None:
        return float("nan")

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Invalid saved prediction value")

    return float(value)


def load_group_predictions(
    records,
    *,
    validation: EnvironmentalPartition,
    fitted_models: set[str],
) -> dict[str, np.ndarray]:
    """Verify and align saved candidate predictions."""

    row_indices = {row_id: index for index, row_id in enumerate(validation.row_ids)}

    predictions = {
        name: np.full(
            validation.sample_count,
            np.nan,
            dtype=np.float64,
        )
        for name in fitted_models
    }

    seen = set()

    for record in records:
        if record.get("partition") != "VALIDATION":
            raise ValueError("Non-validation prediction encountered")

        if record.get("production_approval") is not False:
            raise ValueError("Prediction must remain research-only")

        if group_key(record) != validation.group.key:
            raise ValueError("Prediction group identity mismatch")

        for name, value in validation.group.summary().items():
            if record.get(name) != value:
                raise ValueError(f"Prediction metadata mismatch: {name}")

        model_name = record["model_name"]

        if model_name not in fitted_models:
            raise ValueError("Unexpected prediction model")

        row_id = record["row_id"]

        if row_id not in row_indices:
            raise ValueError("Prediction references an unknown validation row")

        index = row_indices[row_id]

        identity = (
            model_name,
            row_id,
        )

        if identity in seen:
            raise ValueError("Duplicate saved validation prediction")

        seen.add(identity)

        for field, expected in (
            (
                "forecast_origin",
                validation.forecast_origins[index],
            ),
            (
                "target_at",
                validation.target_timestamps[index],
            ),
            (
                "actual_available_at",
                validation.actual_available_timestamps[index],
            ),
        ):
            if parse_timestamp(record[field]) != expected:
                raise ValueError(f"Saved prediction timestamp mismatch: {field}")

        if record["actual_observation_id"] != validation.actual_observation_ids[index]:
            raise ValueError("Saved actual observation identity mismatch")

        actual = parse_optional_prediction(record["actual_value"])

        if actual != validation.y[index]:
            raise ValueError("Saved actual target mismatch")

        saved_persistence = parse_optional_prediction(record["persistence_prediction"])

        expected_persistence = validation.persistence_predictions[index]

        if not (
            saved_persistence == expected_persistence
            or (np.isnan(saved_persistence) and np.isnan(expected_persistence))
        ):
            raise ValueError("Saved persistence prediction mismatch")

        predictions[model_name][index] = parse_optional_prediction(record["predicted_value"])

    expected_count = len(fitted_models) * validation.sample_count

    if len(seen) != expected_count:
        raise ValueError("Incomplete validation prediction matrix")

    return predictions


def select_environmental_group(
    training: EnvironmentalPartition,
    validation: EnvironmentalPartition,
    *,
    candidate_predictions: dict[str, np.ndarray],
    candidate_records: dict[str, dict],
    ml_config: EnvironmentalMLConfig,
    baseline_config: EnvironmentalBaselineConfig,
) -> dict:
    """Choose a provisional strategy using matched validation evidence."""

    verify_training_pair(
        training,
        validation,
    )

    result = {
        **validation.group.summary(),
        "selection_status": "ABSTAIN",
        "selected_strategy": None,
        "selected_model": None,
        "selected_artifact_path": None,
        "selected_artifact_sha256": None,
        "selected_validation_metrics": None,
        "matched_validation_metrics": None,
        "matched_improvement_percent": None,
        "selection_reason": None,
        "candidate_comparisons": [],
        "test_evaluated": False,
        "forecast_reliability_established": False,
        "production_approval": False,
    }

    if training.sample_count == 0:
        result["selection_reason"] = "NO_TRAINING_TARGETS"

        return result

    training_median = float(np.median(training.y))

    persistence = np.asarray(
        validation.persistence_predictions,
        dtype=np.float64,
    )

    median_predictions = np.full(
        validation.sample_count,
        training_median,
        dtype=np.float64,
    )

    baseline_mask = np.isfinite(persistence) & np.isfinite(median_predictions)

    baselines = {
        "persistence": persistence,
        "training_median": median_predictions,
    }

    baseline_scores = {
        name: score_partition(
            validation,
            predictions,
            mask=baseline_mask,
        )
        for name, predictions in baselines.items()
    }

    result["baseline_comparisons"] = baseline_scores

    result["training_target_median"] = training_median

    baseline_policy = assess_baseline_coverage(
        baseline_scores["persistence"],
        config=baseline_config,
    )

    result["baseline_evidence_policy"] = baseline_policy

    verified_candidates = {}

    for name, predictions in candidate_predictions.items():
        if name not in candidate_records:
            raise ValueError("Missing candidate report")

        candidate = candidate_records[name]

        if candidate["status"] != "FITTED":
            raise ValueError("Prediction belongs to an unfitted model")

        evaluation = evaluate_candidate(
            validation,
            predictions=predictions,
            training_median=training_median,
            config=ml_config,
        )

        recorded_eligibility = candidate["eligible_for_independent_evaluation"]

        if evaluation["eligible_for_independent_evaluation"] != recorded_eligibility:
            raise ValueError("Saved candidate eligibility did not reproduce")

        if evaluation["eligible_for_independent_evaluation"]:
            verified_candidates[name] = predictions

    result["verified_eligible_candidates"] = len(verified_candidates)

    if not baseline_policy["eligible_for_research_comparison"]:
        result["selection_reason"] = "INSUFFICIENT_MATCHED_BASELINE_EVIDENCE"

        return result

    strongest_baseline = min(
        baseline_scores,
        key=lambda name: (
            baseline_scores[name]["mae"],
            name,
        ),
    )

    if verified_candidates:
        shared_mask = baseline_mask.copy()

        for predictions in verified_candidates.values():
            shared_mask &= np.isfinite(predictions)

        common_baseline_scores = {
            name: score_partition(
                validation,
                predictions,
                mask=shared_mask,
            )
            for name, predictions in baselines.items()
        }

        common_reference = min(
            common_baseline_scores,
            key=lambda name: (
                common_baseline_scores[name]["mae"]
                if common_baseline_scores[name]["mae"] is not None
                else float("inf"),
                name,
            ),
        )

        common_reference_score = common_baseline_scores[common_reference]

        common_policy = assess_baseline_coverage(
            common_reference_score,
            config=baseline_config,
        )

        common_evidence_sufficient = (
            common_policy["eligible_for_research_comparison"]
            and common_reference_score["coverage"] >= ml_config.minimum_common_coverage
            and min(
                common_reference_score["scored_examples"],
                common_reference_score["unique_actual_targets"],
                common_reference_score["unique_forecast_origins"],
            )
            >= ml_config.minimum_validation_examples
        )

        eligible_on_shared_targets = []

        for name, predictions in verified_candidates.items():
            shared_score = score_partition(
                validation,
                predictions,
                mask=shared_mask,
            )

            improvement = calculate_improvement_percent(
                candidate_mae=shared_score["mae"],
                reference_mae=common_reference_score["mae"],
            )

            accepted = (
                common_evidence_sufficient
                and improvement is not None
                and improvement >= ml_config.minimum_improvement_percent
            )

            comparison = {
                "model_name": name,
                "shared_target_metrics": shared_score,
                "strongest_shared_baseline": (common_reference),
                "shared_baseline_mae": (common_reference_score["mae"]),
                "matched_improvement_percent": (improvement),
                "eligible_after_shared_comparison": (accepted),
            }

            result["candidate_comparisons"].append(comparison)

            if accepted:
                eligible_on_shared_targets.append(comparison)

        if eligible_on_shared_targets:
            winner = min(
                eligible_on_shared_targets,
                key=lambda candidate: (
                    candidate["shared_target_metrics"]["mae"],
                    candidate["model_name"],
                ),
            )

            name = winner["model_name"]

            candidate_record = candidate_records[name]

            result.update(
                {
                    "selection_status": ("PROVISIONAL_SELECTED"),
                    "selected_strategy": "ML",
                    "selected_model": name,
                    "selected_artifact_path": (candidate_record["artifact_path"]),
                    "selected_artifact_sha256": (candidate_record["artifact_sha256"]),
                    "selected_validation_metrics": (
                        score_partition(
                            validation,
                            candidate_predictions[name],
                        )
                    ),
                    "matched_validation_metrics": (winner["shared_target_metrics"]),
                    "matched_improvement_percent": (winner["matched_improvement_percent"]),
                    "selection_reason": ("LOWEST_ELIGIBLE_MAE_ON_SHARED_TARGETS"),
                }
            )

            return result

    result.update(
        {
            "selection_status": ("PROVISIONAL_SELECTED"),
            "selected_strategy": "BASELINE",
            "selected_model": strongest_baseline,
            "selected_validation_metrics": (
                score_partition(
                    validation,
                    baselines[strongest_baseline],
                )
            ),
            "matched_validation_metrics": (baseline_scores[strongest_baseline]),
            "selection_reason": ("NO_ML_CANDIDATE_PASSED_SHARED_COMPARISON"),
        }
    )

    return result


def verify_selected_artifact(
    selection: dict,
    *,
    experiment_directory: Path,
) -> None:
    """Verify selected model files without deserializing them."""

    if selection["selected_strategy"] != "ML":
        return

    relative = Path(selection["selected_artifact_path"])

    if relative.is_absolute():
        raise ValueError("Absolute model artifact path rejected")

    directory = experiment_directory.resolve()

    artifact = (directory / relative).resolve()

    if not artifact.is_relative_to(directory):
        raise ValueError("Model artifact escapes experiment directory")

    validate_checksum(
        artifact,
        selection["selected_artifact_sha256"],
    )


def select_environmental_champions(
    *,
    dataset_directory: str | Path,
    split_directory: str | Path,
    baseline_report_path: str | Path,
    experiment_directory: str | Path,
) -> dict:
    """Select provisional champions for a completed experiment."""

    experiment_directory = Path(experiment_directory)

    baseline_report_path = Path(baseline_report_path)

    ml_report_path = experiment_directory / "environmental_ml_report.json"

    ml_report = read_json(ml_report_path)

    baseline_report = read_json(baseline_report_path)

    if (
        ml_report.get("status") != "COMPLETED"
        or ml_report.get("data_purpose") != "RESEARCH"
        or ml_report.get("test_evaluated") is not False
        or ml_report.get("production_approval") is not False
    ):
        raise ValueError("Completed validation-only research experiment required")

    validate_checksum(
        baseline_report_path,
        ml_report["baseline_report_sha256"],
    )

    if ml_report["validation_prediction_file"] != "validation_predictions.jsonl.gz":
        raise ValueError("Unexpected prediction filename")

    predictions_path = experiment_directory / ml_report["validation_prediction_file"]

    validate_checksum(
        predictions_path,
        ml_report["validation_prediction_sha256"],
    )

    dataset = load_environmental_dataset(
        dataset_directory=dataset_directory,
        split_directory=split_directory,
        include_test=False,
    )

    verify_baseline_report(
        baseline_report,
        dataset,
    )

    if dataset.test_access_enabled:
        raise ValueError("Independent test access is forbidden during selection")

    if (
        ml_report["parent_dataset_sha256"] != dataset.parent_dataset_sha256
        or ml_report["split_manifest_sha256"] != dataset.split_manifest_sha256
        or ml_report["feature_count"] != dataset.feature_count
    ):
        raise ValueError("ML experiment dataset identity mismatch")

    ml_config = EnvironmentalMLConfig(**ml_report["configuration"])

    baseline_config = EnvironmentalBaselineConfig(**baseline_report["configuration"])

    reports = {group_key(report): report for report in ml_report["groups"]}

    expected_groups = {group.key for group in dataset.groups}

    if (
        set(reports) != expected_groups
        or len(reports) != len(ml_report["groups"])
        or len(reports) != ml_report["evaluated_group_count"]
        or len(reports) != ml_report["available_group_count"]
    ):
        raise ValueError("Complete sensor-horizon experiment required")

    grouped_predictions = iter(
        groupby(
            read_jsonl(predictions_path),
            key=group_key,
        )
    )

    selections = []
    total_predictions = 0
    fitted_count = 0
    skipped_count = 0
    verified_eligible_count = 0

    for index, group in enumerate(
        dataset.groups,
        start=1,
    ):
        print(
            f"[{index}/{dataset.group_count}] "
            f"Selecting {group.sensor_instance_id} "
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

        group_report = reports[group.key]

        for field, value in group.summary().items():
            if group_report.get(field) != value:
                raise ValueError("Experiment group metadata mismatch")

        candidates = {
            candidate["model_name"]: candidate for candidate in group_report["candidates"]
        }

        if len(candidates) != len(group_report["candidates"]) or set(candidates) != set(
            ml_config.candidate_models
        ):
            raise ValueError("Incomplete candidate configuration")

        if any(
            candidate["status"] not in ("FITTED", "SKIPPED") for candidate in candidates.values()
        ):
            raise ValueError("Unknown candidate status")

        fitted_models = {
            name for name, candidate in candidates.items() if candidate["status"] == "FITTED"
        }

        fitted_count += len(fitted_models)

        skipped_count += len(candidates) - len(fitted_models)

        if fitted_models:
            try:
                prediction_key, records = next(grouped_predictions)

            except StopIteration as error:
                raise ValueError("Missing prediction group") from error

            if prediction_key != group.key:
                raise ValueError("Prediction group ordering mismatch")

            candidate_predictions = load_group_predictions(
                records,
                validation=validation,
                fitted_models=fitted_models,
            )

            total_predictions += len(fitted_models) * validation.sample_count

        else:
            candidate_predictions = {}

        selection = select_environmental_group(
            training,
            validation,
            candidate_predictions=candidate_predictions,
            candidate_records=candidates,
            ml_config=ml_config,
            baseline_config=baseline_config,
        )

        verify_selected_artifact(
            selection,
            experiment_directory=experiment_directory,
        )

        verified_eligible_count += selection.get(
            "verified_eligible_candidates",
            0,
        )

        selections.append(selection)

        print(
            f"  {selection['selected_strategy']} "
            f"{selection['selected_model']} "
            f"{selection['selection_status']}",
            flush=True,
        )

    if next(grouped_predictions, None) is not None:
        raise ValueError("Unexpected additional prediction groups")

    if (
        total_predictions != ml_report["validation_prediction_count"]
        or fitted_count != ml_report["fitted_candidate_count"]
        or skipped_count != ml_report["skipped_candidate_count"]
        or fitted_count + skipped_count != ml_report["candidate_attempt_count"]
        or verified_eligible_count != ml_report["eligible_candidate_count"]
    ):
        raise ValueError("Experiment report counts did not reproduce")

    ml_selected = sum(selection["selected_strategy"] == "ML" for selection in selections)

    baseline_selected = sum(
        selection["selected_strategy"] == "BASELINE" for selection in selections
    )

    abstained = sum(selection["selection_status"] == "ABSTAIN" for selection in selections)

    return {
        "selection_version": SELECTION_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "parent_dataset_sha256": (dataset.parent_dataset_sha256),
        "split_manifest_sha256": (dataset.split_manifest_sha256),
        "ml_report_sha256": file_sha256(ml_report_path),
        "baseline_report_sha256": file_sha256(baseline_report_path),
        "validation_prediction_sha256": (ml_report["validation_prediction_sha256"]),
        "ml_configuration": ml_config.model_dump(),
        "baseline_configuration": (baseline_config.model_dump()),
        "target_group_count": len(selections),
        "verified_prediction_count": total_predictions,
        "verified_eligible_candidate_count": (verified_eligible_count),
        "ml_selected_groups": ml_selected,
        "baseline_selected_groups": baseline_selected,
        "abstained_groups": abstained,
        "provisional_selected_groups": (ml_selected + baseline_selected),
        "groups": selections,
        "test_evaluated": False,
        "forecast_reliability_established": False,
        "landslide_event_labels_included": False,
        "production_approval": False,
    }


def main() -> None:
    """Select and freeze validation-only forecasting strategies."""

    parser = argparse.ArgumentParser(
        description=("Select provisional environmental forecasting champions")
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
        "--experiment-directory",
        required=True,
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    args = parser.parse_args()

    output_path = Path(args.output)

    if output_path.exists():
        raise FileExistsError(
            "Selection report already exists. "
            "Use a new output filename to preserve selection history."
        )

    report = select_environmental_champions(
        dataset_directory=args.dataset_directory,
        split_directory=args.split_directory,
        baseline_report_path=args.baseline_report,
        experiment_directory=args.experiment_directory,
    )

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with output_path.open(
        "x",
        encoding="utf-8",
    ) as handle:
        json.dump(
            report,
            handle,
            indent=4,
            allow_nan=False,
        )

    print(
        json.dumps(
            {key: value for key, value in report.items() if key != "groups"},
            indent=4,
        )
    )

    print(f"Provisional selection report: {output_path}")


if __name__ == "__main__":
    main()
