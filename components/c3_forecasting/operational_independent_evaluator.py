"""Independent evaluation of operational GeoNex C3 candidates."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np

from components.c3_forecasting.environmental_ml_training import (
    predict_candidate,
)
from components.c3_forecasting.model_artifacts import (
    runtime_versions,
)
from components.c3_forecasting.operational_ml_adapter import (
    OperationalMLGroup,
    build_operational_ml_inputs,
    group_key,
    load_json,
    make_partition,
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    TRAINING_VERSION,
    calculate_error_metrics,
    calculate_improvement_percent,
    canonical_sha256,
    write_json,
)

EVALUATION_VERSION = "operational-independent-evaluation-1.0.0"

MINIMUM_TEST_EXAMPLES = 30

MINIMUM_TEST_COVERAGE = 0.90

MINIMUM_BASELINE_IMPROVEMENT_PERCENT = 1.0


def verify_document_checksum(
    document: dict,
    checksum_field: str,
) -> None:
    """Verify a generated artifact's embedded content checksum."""

    payload = dict(document)

    expected = payload.pop(
        checksum_field,
        None,
    )

    if not isinstance(expected, str) or canonical_sha256(payload) != expected:
        raise ValueError(f"Invalid document checksum: {checksum_field}")


def verify_training_report(
    *,
    report: dict,
    dataset: dict,
    split: dict,
) -> None:
    """Verify the original operational training report."""

    verify_document_checksum(
        report,
        "training_report_sha256",
    )

    if report["training_version"] != TRAINING_VERSION:
        raise ValueError("Unsupported operational training version")

    if report["dataset_sha256"] != dataset["dataset_sha256"]:
        raise ValueError("Training dataset checksum mismatch")

    if report["split_sha256"] != split["split_sha256"]:
        raise ValueError("Training split checksum mismatch")

    if report["source_origin"] != dataset["source_origin"]:
        raise ValueError("Training source origin mismatch")

    if report["independent_test_loaded"]:
        raise ValueError("Training report already accessed test data")

    if report["production_approval"]:
        raise ValueError("Unexpected production approval in training report")

    if report["selected_candidate_count"] != len(report["artifacts"]):
        raise ValueError("Selected candidate count mismatch")

    model_ids = [artifact["model_id"] for artifact in report["artifacts"]]

    if len(model_ids) != len(set(model_ids)):
        raise ValueError("Duplicate selected candidate identity")

    selected_artifacts = [
        group["artifact"] for group in report["groups"] if group["artifact"] is not None
    ]

    if selected_artifacts != report["artifacts"]:
        raise ValueError("Training group artifact references mismatch")


def resolve_candidate_directory(
    run_directory: Path,
    artifact: dict,
) -> Path:
    """Resolve a candidate without permitting path traversal."""

    model_id = artifact["model_id"]

    if not isinstance(model_id, str):
        raise ValueError("Invalid model identity")

    if (
        re.fullmatch(
            r"[0-9a-f]{32}",
            model_id,
        )
        is None
    ):
        raise ValueError("Invalid model identity")

    if artifact["candidate_directory"] != model_id:
        raise ValueError("Candidate directory identity mismatch")

    root = run_directory.resolve()

    directory = (root / model_id).resolve()

    if directory.parent != root:
        raise ValueError("Candidate directory is outside training run")

    if not directory.is_dir():
        raise ValueError("Candidate directory does not exist")

    return directory


def read_candidate_file(
    directory: Path,
    filename: str,
) -> bytes:
    """Read a fixed candidate file beneath its verified directory."""

    allowed_files = {
        "candidate_metadata.json",
        "model.joblib",
    }

    if filename not in allowed_files:
        raise ValueError("Unexpected candidate filename")

    path = (directory / filename).resolve()

    if path.parent != directory.resolve():
        raise ValueError("Candidate file is outside its directory")

    if not path.is_file():
        raise ValueError(f"Missing candidate file: {filename}")

    return path.read_bytes()


def load_verified_candidate_metadata(
    *,
    run_directory: Path,
    artifact: dict,
) -> tuple[dict, bytes]:
    """Verify metadata and return exact checked model bytes."""

    if (
        artifact["metadata_file"] != "candidate_metadata.json"
        or artifact["model_file"] != "model.joblib"
    ):
        raise ValueError("Unexpected candidate artifact filenames")

    directory = resolve_candidate_directory(
        run_directory,
        artifact,
    )

    metadata_bytes = read_candidate_file(
        directory,
        "candidate_metadata.json",
    )

    metadata_file_digest = hashlib.sha256(metadata_bytes).hexdigest()

    if metadata_file_digest != artifact["metadata_file_sha256"]:
        raise ValueError("Candidate metadata file checksum mismatch")

    metadata = json.loads(metadata_bytes.decode("utf-8"))

    verify_document_checksum(
        metadata,
        "candidate_metadata_sha256",
    )

    if metadata["candidate_metadata_sha256"] != artifact["candidate_metadata_sha256"]:
        raise ValueError("Candidate metadata checksum mismatch")

    if metadata["model_id"] != artifact["model_id"]:
        raise ValueError("Candidate model identity mismatch")

    if metadata["model_name"] != artifact["model_name"]:
        raise ValueError("Candidate algorithm mismatch")

    if metadata["candidate_status"] != "AWAITING_INDEPENDENT_EVALUATION":
        raise ValueError("Candidate is not awaiting independent evaluation")

    model_bytes = read_candidate_file(
        directory,
        "model.joblib",
    )

    model_digest = hashlib.sha256(model_bytes).hexdigest()

    if (
        model_digest != artifact["model_artifact_sha256"]
        or model_digest != metadata["model_artifact_sha256"]
    ):
        raise ValueError("Candidate model artifact checksum mismatch")

    return metadata, model_bytes


def verify_candidate_group(
    *,
    metadata: dict,
    group: OperationalMLGroup,
    report: dict,
    group_report: dict,
) -> None:
    """Verify model metadata against reconstructed inputs."""

    expected = {
        "candidate_version": TRAINING_VERSION,
        "source_origin": group.source_origin,
        "zone_id": group.group.zone_id,
        "target_sensor_instance_id": (group.group.sensor_instance_id),
        "target_family": group.group.family,
        "target_canonical_unit": (group.group.canonical_unit),
        "target_calibration_version": (group.calibration_version),
        "horizon_seconds": group.group.horizon_seconds,
        "training_dataset_sha256": group.dataset_sha256,
        "training_split_sha256": group.split_sha256,
        "feature_names": list(group.training.feature_names),
        "feature_references": [
            reference.model_dump(mode="json") for reference in group.feature_references
        ],
        "training_row_ids": list(group.training.row_ids),
        "validation_row_ids": list(group.validation.row_ids),
        "training_example_count": (group.training.sample_count),
        "validation_example_count": (group.validation.sample_count),
        "planned_test_examples": (group.planned_test_examples),
        "model_name": group_report["selected_candidate"],
        "validation_results": (group_report["selected_validation"]),
        "ml_configuration": report["ml_configuration"],
        "runtime_versions": runtime_versions(),
        **group.configuration_hashes,
    }

    for name, value in expected.items():
        if metadata.get(name) != value:
            raise ValueError(f"Candidate compatibility mismatch: {name}")

    for name in (
        "independent_test_completed",
        "independently_verified",
        "operational_registry_registered",
        "forecasting_authorized",
        "automatic_warning_authorized",
        "production_approval",
    ):
        if metadata.get(name) is not False:
            raise ValueError(f"Unexpected candidate state: {name}")


def development_data_cutoff(
    *,
    examples: dict[str, dict],
    group: OperationalMLGroup,
) -> datetime:
    """Determine when all model-development labels were known."""

    row_ids = group.training.row_ids + group.validation.row_ids

    timestamps = []

    for example_id in row_ids:
        example = examples[example_id]

        timestamps.extend(
            (
                parse_timestamp(example["actual_observed_at"]),
                parse_timestamp(example["actual_available_at"]),
                parse_timestamp(example["actual_stored_at"]),
            )
        )

    if not timestamps:
        raise ValueError("No model-development timestamps")

    return max(timestamps)


def select_independent_assignments(
    *,
    split: dict,
    group: OperationalMLGroup,
) -> list[dict]:
    """Return all planned test assignments for one target."""

    identity = (
        group.source_origin,
        group.group.zone_id,
        group.group.sensor_instance_id,
        group.group.horizon_seconds,
    )

    assignments = [
        assignment
        for assignment in split["assignments"]
        if (group_key(assignment) == identity and assignment["planned_partition"] == "TEST")
    ]

    if len(assignments) != group.planned_test_examples:
        raise ValueError("Planned independent test count mismatch")

    return sorted(
        assignments,
        key=lambda assignment: parse_timestamp(assignment["forecast_origin"]),
    )


def evaluate_test_metrics(
    *,
    actual: np.ndarray,
    predictions: np.ndarray,
    persistence: np.ndarray,
    training_median: float,
    planned_examples: int,
    policy: dict,
) -> dict:
    """Evaluate predictions against identical test targets."""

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
        np.full(
            actual.shape,
            training_median,
            dtype=np.float64,
        ),
    )

    strongest_baseline, baseline_mae = min(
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

    improvement = calculate_improvement_percent(
        candidate_mae=candidate_metrics["mae"],
        baseline_mae=baseline_mae,
    )

    scored = candidate_metrics["sample_count"]

    if planned_examples < scored:
        raise ValueError("Scored test count exceeds planned count")

    coverage = scored / planned_examples if planned_examples else 0.0

    reasons = []

    if scored < policy["minimum_test_examples"]:
        reasons.append("INSUFFICIENT_TEST_EXAMPLES")

    if coverage < policy["minimum_test_coverage"]:
        reasons.append("INSUFFICIENT_TEST_COVERAGE")

    if improvement is None:
        reasons.append("PERFECT_BASELINE_CANNOT_BE_IMPROVED")

    elif improvement < policy["minimum_baseline_improvement_percent"]:
        reasons.append("INSUFFICIENT_BASELINE_IMPROVEMENT")

    return {
        "planned_test_examples": planned_examples,
        "scored_test_examples": scored,
        "test_coverage": coverage,
        "candidate_metrics": candidate_metrics,
        "persistence_metrics": persistence_metrics,
        "training_median_metrics": median_metrics,
        "strongest_baseline": strongest_baseline,
        "strongest_baseline_mae": baseline_mae,
        "improvement_percent": improvement,
        "evaluation_policy_passed": not reasons,
        "rejection_reasons": reasons,
    }


def evaluate_selected_candidate(
    *,
    artifact: dict,
    metadata: dict,
    model_bytes: bytes,
    group: OperationalMLGroup,
    dataset: dict,
    split: dict,
    policy: dict,
    evaluation_at: datetime,
    trust_local_candidates: bool,
) -> dict:
    """Evaluate one candidate without fitting or updating it."""

    examples = {example["example_id"]: example for example in dataset["examples"]}

    snapshots = {snapshot["snapshot_sha256"]: snapshot for snapshot in dataset["feature_snapshots"]}

    assignments = select_independent_assignments(
        split=split,
        group=group,
    )

    cutoff = development_data_cutoff(
        examples=examples,
        group=group,
    )

    test_examples = []

    excluded_rows = []

    for assignment in assignments:
        example = examples[assignment["example_id"]]

        origin = parse_timestamp(example["forecast_origin"])

        if origin <= cutoff:
            raise ValueError("Independent test overlaps model development")

        if assignment["partition"] != "TEST":
            excluded_rows.append(
                {
                    "example_id": example["example_id"],
                    "forecast_origin": (example["forecast_origin"]),
                    "target_at": example["target_at"],
                    "partition": assignment["partition"],
                    "reason": assignment.get("reason"),
                }
            )

            continue

        stored_at = parse_timestamp(example["actual_stored_at"])

        available_at = parse_timestamp(example["actual_available_at"])

        if stored_at > evaluation_at or available_at > evaluation_at:
            raise ValueError("Independent test actual is not yet available")

        test_examples.append(example)

    result = {
        "model_id": artifact["model_id"],
        "model_name": metadata["model_name"],
        "model_artifact_sha256": (metadata["model_artifact_sha256"]),
        "candidate_metadata_sha256": (metadata["candidate_metadata_sha256"]),
        "source_origin": group.source_origin,
        "zone_id": group.group.zone_id,
        "sensor_instance_id": (group.group.sensor_instance_id),
        "family": group.group.family,
        "canonical_unit": group.group.canonical_unit,
        "calibration_version": group.calibration_version,
        "horizon_seconds": group.group.horizon_seconds,
        "model_development_data_cutoff": cutoff.isoformat(),
        "planned_test_examples": (group.planned_test_examples),
        "excluded_test_rows": excluded_rows,
        "status": "NO_AVAILABLE_TEST_EXAMPLES",
        "model_artifact_loaded": False,
        "independent_test_completed": False,
        "evaluation_policy_passed": False,
        "metrics": None,
        "predictions": [],
        "production_approval": False,
    }

    if not test_examples:
        return result

    test = make_partition(
        group=group.group,
        examples=test_examples,
        snapshots=snapshots,
        references=group.feature_references,
        expected_configuration=group.configuration_hashes,
        partition="TEST",
        allow_independent_test=True,
    )

    development_rows = set(group.training.row_ids) | set(group.validation.row_ids)

    if development_rows.intersection(test.row_ids):
        raise ValueError("Independent test row identity overlap")

    development_actual_ids = set(group.training.actual_observation_ids) | set(
        group.validation.actual_observation_ids
    )

    if development_actual_ids.intersection(test.actual_observation_ids):
        raise ValueError("Independent test actual observation overlap")

    if test.feature_names != group.training.feature_names:
        raise ValueError("Independent test feature schema mismatch")

    if not trust_local_candidates:
        raise ValueError("Explicit local candidate trust is required")

    # Joblib deserialization can execute code.
    # Only load bytes from explicitly trusted local artifacts.

    pipeline = joblib.load(io.BytesIO(model_bytes))

    result["model_artifact_loaded"] = True

    predictions = predict_candidate(
        pipeline,
        test,
        model_name=metadata["model_name"],
    )

    training_median = float(np.median(group.training.y))

    metrics = evaluate_test_metrics(
        actual=test.y,
        predictions=predictions,
        persistence=test.persistence_predictions,
        training_median=training_median,
        planned_examples=group.planned_test_examples,
        policy=policy,
    )

    rows = []

    for index, example_id in enumerate(test.row_ids):
        example = examples[example_id]

        predicted = float(predictions[index])

        actual = float(test.y[index])

        rows.append(
            {
                "example_id": example_id,
                "forecast_origin": (example["forecast_origin"]),
                "target_at": example["target_at"],
                "predicted_value": predicted,
                "baseline_value": float(test.persistence_predictions[index]),
                "actual_value": actual,
                "actual_observation_id": (example["actual_observation_id"]),
                "actual_event_id": (example.get("actual_event_id")),
                "actual_observed_at": (example["actual_observed_at"]),
                "actual_available_at": (example["actual_available_at"]),
                "actual_stored_at": (example["actual_stored_at"]),
                "actual_eligible": (example["actual_eligible"]),
                "actual_is_estimated": (example["actual_is_estimated"]),
                "absolute_error": abs(predicted - actual),
            }
        )

    result["metrics"] = metrics

    result["predictions"] = rows

    result["independent_test_completed"] = True

    result["evaluation_policy_passed"] = metrics["evaluation_policy_passed"]

    result["status"] = (
        "INDEPENDENT_TEST_POLICY_PASSED"
        if metrics["evaluation_policy_passed"]
        else "INDEPENDENT_TEST_POLICY_FAILED"
    )

    return result


def run_independent_evaluation(
    *,
    dataset: dict,
    split: dict,
    training_report_path: str | Path,
    trust_local_candidates: bool = False,
) -> dict:
    """Evaluate all validation-selected candidates."""

    training_report_path = Path(training_report_path)

    report = load_json(training_report_path)

    verify_training_report(
        report=report,
        dataset=dataset,
        split=split,
    )

    # Reconstruct training and validation identities
    # without fitting another model.

    inputs = build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    if report["prepared_group_count"] != len(inputs.groups):
        raise ValueError("Reconstructed training group count mismatch")

    if report["artifacts"] and not trust_local_candidates:
        raise ValueError("Explicit local candidate trust is required")

    config = report["ml_configuration"]

    policy = {
        "minimum_test_examples": max(
            MINIMUM_TEST_EXAMPLES,
            split["configuration"].get(
                "minimum_test_examples",
                MINIMUM_TEST_EXAMPLES,
            ),
        ),
        "minimum_test_coverage": max(
            MINIMUM_TEST_COVERAGE,
            config["minimum_validation_coverage"],
            config["minimum_common_coverage"],
        ),
        "minimum_baseline_improvement_percent": max(
            MINIMUM_BASELINE_IMPROVEMENT_PERCENT,
            config["minimum_improvement_percent"],
        ),
    }

    groups = {
        (
            group.source_origin,
            group.group.zone_id,
            group.group.sensor_instance_id,
            group.group.horizon_seconds,
        ): group
        for group in inputs.groups
    }

    evaluation_at = datetime.now(UTC)

    results = []

    for group_report in report["groups"]:
        artifact = group_report["artifact"]

        if artifact is None:
            continue

        try:
            key = group_key(group_report)

            group = groups.get(key)

            if group is None:
                raise ValueError("Candidate input group not found")

            metadata, model_bytes = load_verified_candidate_metadata(
                run_directory=(training_report_path.parent),
                artifact=artifact,
            )

            verify_candidate_group(
                metadata=metadata,
                group=group,
                report=report,
                group_report=group_report,
            )

            result = evaluate_selected_candidate(
                artifact=artifact,
                metadata=metadata,
                model_bytes=model_bytes,
                group=group,
                dataset=dataset,
                split=split,
                policy=policy,
                evaluation_at=evaluation_at,
                trust_local_candidates=(trust_local_candidates),
            )

        except (
            ValueError,
            KeyError,
            TypeError,
            OSError,
            EOFError,
            ArithmeticError,
        ) as error:
            result = {
                "model_id": artifact["model_id"],
                "model_name": artifact["model_name"],
                "status": "EVALUATION_FAILED",
                "issue": str(error),
                "independent_test_completed": False,
                "evaluation_policy_passed": False,
                "production_approval": False,
            }

        results.append(result)

    evaluated_count = sum(result["independent_test_completed"] for result in results)

    passed_count = sum(result["evaluation_policy_passed"] for result in results)

    if not results:
        status = "NO_SELECTED_CANDIDATES"

    elif passed_count:
        status = "TEST_POLICY_PASSED_CANDIDATES_AVAILABLE"

    elif evaluated_count:
        status = "NO_TEST_POLICY_WINNERS"

    else:
        status = "NO_CANDIDATES_EVALUATED"

    output = {
        "evaluation_version": EVALUATION_VERSION,
        "status": status,
        "evaluation_partition": "INDEPENDENT_TEST",
        "evaluation_completed_at": (evaluation_at.isoformat()),
        "training_run_id": report["run_id"],
        "training_report_sha256": (report["training_report_sha256"]),
        "source_origin": dataset["source_origin"],
        "dataset_sha256": dataset["dataset_sha256"],
        "split_sha256": split["split_sha256"],
        "policy": policy,
        "candidate_count": len(results),
        "evaluated_candidate_count": evaluated_count,
        "test_policy_passed_count": passed_count,
        "test_policy_failed_count": (evaluated_count - passed_count),
        "passed_horizons_seconds": sorted(
            {result["horizon_seconds"] for result in results if result["evaluation_policy_passed"]}
        ),
        "results": results,
        "models_retrained": False,
        "independent_test_completed": (bool(results) and evaluated_count == len(results)),
        "operational_models_registered": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    output["evaluation_report_sha256"] = canonical_sha256(output)

    return output


def main() -> None:
    """Run independent evaluation from local development files."""

    parser = argparse.ArgumentParser(
        description=("Independently evaluate operational C3 candidates")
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
        "--training-report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--trust-local-candidates",
        action="store_true",
    )

    args = parser.parse_args()

    if args.output.exists():
        parser.error("Evaluation output already exists")

    result = run_independent_evaluation(
        dataset=load_json(args.dataset),
        split=load_json(args.split),
        training_report_path=args.training_report,
        trust_local_candidates=(args.trust_local_candidates),
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_json(
        args.output,
        result,
    )

    summary = {key: value for key, value in result.items() if key != "results"}

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Independent evaluation report:",
        args.output,
    )


if __name__ == "__main__":
    main()
