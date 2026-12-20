"""Register independently evaluated GeoNex operational candidates."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from components.c3_forecasting.operational_independent_evaluator import (
    EVALUATION_VERSION,
    MINIMUM_BASELINE_IMPROVEMENT_PERCENT,
    MINIMUM_TEST_COVERAGE,
    MINIMUM_TEST_EXAMPLES,
    development_data_cutoff,
    evaluate_test_metrics,
    load_verified_candidate_metadata,
    select_independent_assignments,
    verify_candidate_group,
    verify_document_checksum,
    verify_training_report,
)
from components.c3_forecasting.operational_ml_adapter import (
    OperationalMLGroup,
    build_operational_ml_inputs,
    group_key,
    load_json,
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
    file_sha256,
    write_json,
)
from components.c3_forecasting.operational_model_compatibility import (
    OperationalModelManifest,
)
from components.c3_forecasting.operational_model_verification import (
    EvaluationPolicy,
    OperationalEvaluationEvidence,
    OperationalEvaluationRow,
    calculate_model_contract_sha256,
    evaluate_operational_evidence,
    validate_evaluation_evidence,
)
from components.c3_forecasting.operational_model_verification import (
    canonical_sha256 as registry_canonical_sha256,
)

REGISTRATION_VERSION = "operational-model-registration-1.0.0"

DEFAULT_REGISTRY = Path("model_storage/c3/operational")


def verify_independent_report(
    *,
    evaluation: dict,
    training_report: dict,
    dataset: dict,
    split: dict,
) -> None:
    """Verify independent evaluation report consistency."""

    verify_document_checksum(
        evaluation,
        "evaluation_report_sha256",
    )

    expected = {
        "evaluation_version": EVALUATION_VERSION,
        "evaluation_partition": "INDEPENDENT_TEST",
        "training_run_id": training_report["run_id"],
        "training_report_sha256": (training_report["training_report_sha256"]),
        "source_origin": dataset["source_origin"],
        "dataset_sha256": dataset["dataset_sha256"],
        "split_sha256": split["split_sha256"],
    }

    for name, value in expected.items():
        if evaluation.get(name) != value:
            raise ValueError(f"Independent evaluation identity mismatch: {name}")

    if evaluation["models_retrained"]:
        raise ValueError("Independent evaluator retrained candidates")

    if evaluation["production_approval"]:
        raise ValueError("Unexpected production approval")

    results = evaluation["results"]

    selected_ids = {artifact["model_id"] for artifact in training_report["artifacts"]}

    result_ids = [result["model_id"] for result in results]

    if len(result_ids) != len(set(result_ids)):
        raise ValueError("Duplicate independent evaluation result")

    if set(result_ids) != selected_ids:
        raise ValueError("Independent evaluation candidate identities mismatch")

    if evaluation["candidate_count"] != len(results):
        raise ValueError("Independent evaluation candidate count mismatch")

    passed_count = sum(result["evaluation_policy_passed"] for result in results)

    if evaluation["test_policy_passed_count"] != passed_count:
        raise ValueError("Passed evaluation count mismatch")

    evaluated_at = parse_timestamp(evaluation["evaluation_completed_at"])

    if evaluated_at > datetime.now(UTC):
        raise ValueError("Evaluation completion is in the future")

    config = training_report["ml_configuration"]

    expected_policy = {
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

    if evaluation["policy"] != expected_policy:
        raise ValueError("Independent evaluation policy mismatch")


def build_verified_evaluation_rows(
    *,
    result: dict,
    group: OperationalMLGroup,
    dataset: dict,
    split: dict,
    evaluated_at: datetime,
) -> tuple[OperationalEvaluationRow, ...]:
    """Reconstruct registry evidence from the original test split."""

    if not result["independent_test_completed"]:
        raise ValueError("Independent test not completed")

    examples = {example["example_id"]: example for example in dataset["examples"]}

    assignments = select_independent_assignments(
        split=split,
        group=group,
    )

    declared_predictions = result["predictions"]

    predictions = {row["example_id"]: row for row in declared_predictions}

    if len(predictions) != len(declared_predictions):
        raise ValueError("Duplicate independent prediction row")

    eligible_ids = {
        assignment["example_id"] for assignment in assignments if assignment["partition"] == "TEST"
    }

    if set(predictions) != eligible_ids:
        raise ValueError("Independent test prediction completeness mismatch")

    declared_excluded = result["excluded_test_rows"]

    excluded = {row["example_id"]: row for row in declared_excluded}

    if len(excluded) != len(declared_excluded):
        raise ValueError("Duplicate excluded test row")

    expected_excluded_ids = {
        assignment["example_id"] for assignment in assignments if assignment["partition"] != "TEST"
    }

    if set(excluded) != expected_excluded_ids:
        raise ValueError("Excluded independent test identities mismatch")

    cutoff = development_data_cutoff(
        examples=examples,
        group=group,
    )

    if parse_timestamp(result["model_development_data_cutoff"]) != cutoff:
        raise ValueError("Model development cutoff mismatch")

    rows = []

    for assignment in assignments:
        example_id = assignment["example_id"]

        example = examples[example_id]

        origin = parse_timestamp(example["forecast_origin"])

        target = parse_timestamp(example["target_at"])

        if origin <= cutoff:
            raise ValueError("Independent test overlaps model development")

        if assignment["partition"] != "TEST":
            excluded_row = excluded[example_id]

            expected_excluded = {
                "forecast_origin": example["forecast_origin"],
                "target_at": example["target_at"],
                "partition": assignment["partition"],
                "reason": assignment.get("reason"),
            }

            for name, value in expected_excluded.items():
                if excluded_row.get(name) != value:
                    raise ValueError(f"Excluded row metadata mismatch: {name}")

            # Preserve unavailable planned examples in
            # the registry evaluation coverage denominator.

            rows.append(
                OperationalEvaluationRow(
                    forecast_origin=origin,
                    target_at=target,
                    actual_eligible=False,
                    actual_is_estimated=False,
                )
            )

            continue

        prediction = predictions[example_id]

        expected = {
            "forecast_origin": example["forecast_origin"],
            "target_at": example["target_at"],
            "baseline_value": example["baseline_value"],
            "actual_value": example["actual_value"],
            "actual_observation_id": (example["actual_observation_id"]),
            "actual_event_id": (example.get("actual_event_id")),
            "actual_observed_at": (example["actual_observed_at"]),
            "actual_available_at": (example["actual_available_at"]),
            "actual_stored_at": (example["actual_stored_at"]),
            "actual_eligible": example["actual_eligible"],
            "actual_is_estimated": (example["actual_is_estimated"]),
        }

        for name, value in expected.items():
            if prediction.get(name) != value:
                raise ValueError(f"Independent actual evidence mismatch: {name}")

        if not example["actual_eligible"]:
            raise ValueError("Ineligible test observation")

        if example["actual_is_estimated"]:
            raise ValueError("Estimated test observation")

        available_at = parse_timestamp(example["actual_available_at"])

        stored_at = parse_timestamp(example["actual_stored_at"])

        if available_at > evaluated_at or stored_at > evaluated_at:
            raise ValueError("Test actual was not known at evaluation time")

        row = OperationalEvaluationRow(
            forecast_origin=origin,
            target_at=target,
            predicted_value=prediction["predicted_value"],
            baseline_value=prediction["baseline_value"],
            actual_value=prediction["actual_value"],
            actual_observation_id=(prediction["actual_observation_id"]),
            actual_observed_at=parse_timestamp(example["actual_observed_at"]),
            actual_available_at=available_at,
            actual_eligible=True,
            actual_is_estimated=False,
        )

        rows.append(row)

    return tuple(rows)


def recalculate_independent_metrics(
    *,
    rows: tuple[OperationalEvaluationRow, ...],
    group: OperationalMLGroup,
    policy: dict,
    result: dict,
) -> dict:
    """Recalculate independent test metrics before registration."""

    eligible = [
        row
        for row in rows
        if (
            row.actual_eligible
            and not row.actual_is_estimated
            and row.actual_value is not None
            and row.predicted_value is not None
            and row.baseline_value is not None
        )
    ]

    if not eligible:
        raise ValueError("No scored independent test observations")

    actual = np.asarray(
        [row.actual_value for row in eligible],
        dtype=np.float64,
    )

    predictions = np.asarray(
        [row.predicted_value for row in eligible],
        dtype=np.float64,
    )

    persistence = np.asarray(
        [row.baseline_value for row in eligible],
        dtype=np.float64,
    )

    recalculated = evaluate_test_metrics(
        actual=actual,
        predictions=predictions,
        persistence=persistence,
        training_median=float(np.median(group.training.y)),
        planned_examples=len(rows),
        policy=policy,
    )

    if recalculated != result["metrics"]:
        raise ValueError("Independent test metric recalculation mismatch")

    if not recalculated["evaluation_policy_passed"]:
        raise ValueError("Independent test policy did not pass")

    return recalculated


def create_registry_documents(
    *,
    metadata: dict,
    rows: tuple[OperationalEvaluationRow, ...],
    cutoff: datetime,
    evaluated_at: datetime,
    policy: dict,
) -> tuple[
    OperationalModelManifest,
    OperationalEvaluationEvidence,
    bytes,
    dict,
]:
    """Create the existing registry manifest and evidence format."""

    initial_manifest = OperationalModelManifest(
        model_id=metadata["model_id"],
        source_origin=metadata["source_origin"],
        zone_id=metadata["zone_id"],
        target_sensor_instance_id=(metadata["target_sensor_instance_id"]),
        target_family=metadata["target_family"],
        target_canonical_unit=(metadata["target_canonical_unit"]),
        target_calibration_version=(metadata["target_calibration_version"]),
        horizon_seconds=metadata["horizon_seconds"],
        registry_sha256=metadata["registry_sha256"],
        readiness_policy_sha256=(metadata["readiness_policy_sha256"]),
        feature_config_sha256=(metadata["feature_config_sha256"]),
        cross_sensor_config_sha256=(metadata["cross_sensor_config_sha256"]),
        training_dataset_sha256=(metadata["training_dataset_sha256"]),
        evaluation_report_sha256="0" * 64,
        model_artifact_sha256=(metadata["model_artifact_sha256"]),
        training_data_cutoff=cutoff,
        evaluation_completed_at=evaluated_at,
        feature_references=tuple(metadata["feature_references"]),
    )

    contract_sha256 = calculate_model_contract_sha256(initial_manifest)

    evidence = OperationalEvaluationEvidence(
        model_contract_sha256=contract_sha256,
        evaluation_completed_at=evaluated_at,
        rows=rows,
    )

    evidence_bytes = (evidence.model_dump_json(indent=4) + "\n").encode("utf-8")

    evidence_digest = hashlib.sha256(evidence_bytes).hexdigest()

    manifest_data = initial_manifest.model_dump()

    manifest_data["evaluation_report_sha256"] = evidence_digest

    manifest = OperationalModelManifest.model_validate(manifest_data)

    if calculate_model_contract_sha256(manifest) != contract_sha256:
        raise ValueError("Model contract changed during evidence binding")

    validate_evaluation_evidence(
        manifest=manifest,
        evidence=evidence,
    )

    verification_policy = EvaluationPolicy(
        minimum_scored_examples=(policy["minimum_test_examples"]),
        minimum_coverage=(policy["minimum_test_coverage"]),
        minimum_baseline_improvement_percent=(policy["minimum_baseline_improvement_percent"]),
    )

    verification = evaluate_operational_evidence(
        manifest=manifest,
        evidence=evidence,
        policy=verification_policy,
    )

    if verification.get("evaluation_policy_passed") is not True:
        raise ValueError("Existing operational verification policy did not pass")

    return (
        manifest,
        evidence,
        evidence_bytes,
        verification,
    )


def persist_registered_candidate(
    *,
    registry_directory: Path,
    manifest: OperationalModelManifest,
    evidence_bytes: bytes,
    model_bytes: bytes,
    metadata: dict,
    training_report: dict,
    evaluation: dict,
    verification: dict,
) -> dict:
    """Persist a registry candidate without opening its model."""

    registry_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    destination = registry_directory / manifest.model_id

    if destination.exists():
        raise FileExistsError(f"Model already registered: {manifest.model_id}")

    destination.mkdir(
        parents=False,
        exist_ok=False,
    )

    model_path = destination / "model.joblib"

    evaluation_path = destination / "evaluation_report.json"

    manifest_path = destination / "manifest.json"

    metadata_path = destination / "candidate_metadata.json"

    receipt_path = destination / "registration_receipt.json"

    with model_path.open("xb") as handle:
        handle.write(model_bytes)

    with evaluation_path.open("xb") as handle:
        handle.write(evidence_bytes)

    write_json(
        metadata_path,
        metadata,
    )

    if file_sha256(model_path) != manifest.model_artifact_sha256:
        raise ValueError("Registered model checksum mismatch")

    if file_sha256(evaluation_path) != manifest.evaluation_report_sha256:
        raise ValueError("Registered evaluation checksum mismatch")

    manifest_payload = manifest.model_dump(mode="json")

    manifest_bytes = (
        json.dumps(
            manifest_payload,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")

    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()

    manifest_content_digest = registry_canonical_sha256(manifest.model_dump(mode="json"))

    receipt = {
        "registration_version": REGISTRATION_VERSION,
        "registration_status": ("REGISTERED_CANDIDATE"),
        "registered_at": datetime.now(UTC).isoformat(),
        "model_id": manifest.model_id,
        "model_name": metadata["model_name"],
        "runtime_versions": metadata["runtime_versions"],
        "source_origin": metadata["source_origin"],
        "zone_id": metadata["zone_id"],
        "sensor_instance_id": (metadata["target_sensor_instance_id"]),
        "horizon_seconds": manifest.horizon_seconds,
        "model_artifact_sha256": (manifest.model_artifact_sha256),
        "manifest_file_sha256": manifest_digest,
        "manifest_sha256": manifest_content_digest,
        "evaluation_file_sha256": (manifest.evaluation_report_sha256),
        "model_contract_sha256": (calculate_model_contract_sha256(manifest)),
        "candidate_metadata_sha256": (metadata["candidate_metadata_sha256"]),
        "candidate_metadata_file_sha256": file_sha256(metadata_path),
        "source_training_report_sha256": (training_report["training_report_sha256"]),
        "source_evaluation_report_sha256": (evaluation["evaluation_report_sha256"]),
        "training_dataset_sha256": (metadata["training_dataset_sha256"]),
        "training_split_sha256": (metadata["training_split_sha256"]),
        "evaluation_verification": verification,
        "model_artifact_loaded": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    receipt["registration_receipt_sha256"] = canonical_sha256(receipt)

    write_json(
        receipt_path,
        receipt,
    )

    # Publish the manifest last. Until this exists,
    # the directory is not a complete registry candidate.

    with manifest_path.open("xb") as handle:
        handle.write(manifest_bytes)

    return {
        "model_id": manifest.model_id,
        "model_name": metadata["model_name"],
        "source_origin": metadata["source_origin"],
        "zone_id": metadata["zone_id"],
        "sensor_instance_id": (metadata["target_sensor_instance_id"]),
        "horizon_seconds": manifest.horizon_seconds,
        "status": "REGISTERED_CANDIDATE",
        "registry_directory": str(destination),
        "manifest_file_sha256": manifest_digest,
        "manifest_sha256": manifest_content_digest,
        "registration_receipt_sha256": (receipt["registration_receipt_sha256"]),
        "production_approval": False,
    }


def register_operational_candidates(
    *,
    dataset: dict,
    split: dict,
    training_report_path: str | Path,
    evaluation_report_path: str | Path,
    registry_directory: str | Path = DEFAULT_REGISTRY,
    acknowledge_local_registration: bool = False,
) -> dict:
    """Register qualifying locally generated model candidates."""

    training_report_path = Path(training_report_path)

    evaluation_report_path = Path(evaluation_report_path)

    registry_directory = Path(registry_directory)

    training_report = load_json(training_report_path)

    evaluation = load_json(evaluation_report_path)

    verify_training_report(
        report=training_report,
        dataset=dataset,
        split=split,
    )

    verify_independent_report(
        evaluation=evaluation,
        training_report=training_report,
        dataset=dataset,
        split=split,
    )

    inputs = build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    groups = {
        (
            group.source_origin,
            group.group.zone_id,
            group.group.sensor_instance_id,
            group.group.horizon_seconds,
        ): group
        for group in inputs.groups
    }

    selected = {
        group_report["artifact"]["model_id"]: group_report
        for group_report in training_report["groups"]
        if group_report["artifact"] is not None
    }

    qualifying = [result for result in evaluation["results"] if result["evaluation_policy_passed"]]

    if qualifying and not acknowledge_local_registration:
        raise ValueError("Local candidate registration acknowledgement required")

    evaluated_at = parse_timestamp(evaluation["evaluation_completed_at"])

    registered = []

    rejected = []

    for result in qualifying:
        model_id = result["model_id"]

        try:
            if result["status"] != "INDEPENDENT_TEST_POLICY_PASSED":
                raise ValueError("Unexpected independent evaluation status")

            group_report = selected[model_id]

            artifact = group_report["artifact"]

            group = groups.get(group_key(group_report))

            if group is None:
                raise ValueError("Original operational group not found")

            metadata, model_bytes = load_verified_candidate_metadata(
                run_directory=(training_report_path.parent),
                artifact=artifact,
            )

            verify_candidate_group(
                metadata=metadata,
                group=group,
                report=training_report,
                group_report=group_report,
            )

            expected_result = {
                "model_id": metadata["model_id"],
                "model_name": metadata["model_name"],
                "model_artifact_sha256": (metadata["model_artifact_sha256"]),
                "candidate_metadata_sha256": (metadata["candidate_metadata_sha256"]),
                "source_origin": group.source_origin,
                "zone_id": group.group.zone_id,
                "sensor_instance_id": (group.group.sensor_instance_id),
                "family": group.group.family,
                "canonical_unit": group.group.canonical_unit,
                "calibration_version": (group.calibration_version),
                "horizon_seconds": (group.group.horizon_seconds),
                "planned_test_examples": (group.planned_test_examples),
            }

            for name, value in expected_result.items():
                if result.get(name) != value:
                    raise ValueError(f"Evaluation candidate mismatch: {name}")

            rows = build_verified_evaluation_rows(
                result=result,
                group=group,
                dataset=dataset,
                split=split,
                evaluated_at=evaluated_at,
            )

            recalculate_independent_metrics(
                rows=rows,
                group=group,
                policy=evaluation["policy"],
                result=result,
            )

            (
                manifest,
                _,
                evidence_bytes,
                verification,
            ) = create_registry_documents(
                metadata=metadata,
                rows=rows,
                cutoff=parse_timestamp(result["model_development_data_cutoff"]),
                evaluated_at=evaluated_at,
                policy=evaluation["policy"],
            )

            entry = persist_registered_candidate(
                registry_directory=registry_directory,
                manifest=manifest,
                evidence_bytes=evidence_bytes,
                model_bytes=model_bytes,
                metadata=metadata,
                training_report=training_report,
                evaluation=evaluation,
                verification=verification,
            )

            registered.append(entry)

        except (
            ValueError,
            KeyError,
            TypeError,
            OSError,
            ArithmeticError,
        ) as error:
            rejected.append(
                {
                    "model_id": model_id,
                    "status": "REGISTRATION_REJECTED",
                    "issue": str(error),
                }
            )

    if registered:
        status = "OPERATIONAL_CANDIDATES_REGISTERED"

    elif qualifying:
        status = "NO_NEW_CANDIDATES_REGISTERED"

    else:
        status = "NO_TEST_POLICY_PASSED_CANDIDATES"

    report = {
        "registration_version": REGISTRATION_VERSION,
        "status": status,
        "created_at": datetime.now(UTC).isoformat(),
        "source_origin": dataset["source_origin"],
        "dataset_sha256": dataset["dataset_sha256"],
        "split_sha256": split["split_sha256"],
        "training_report_sha256": (training_report["training_report_sha256"]),
        "evaluation_report_sha256": (evaluation["evaluation_report_sha256"]),
        "qualifying_candidate_count": len(qualifying),
        "registered_candidate_count": len(registered),
        "rejected_candidate_count": len(rejected),
        "registered_horizons_seconds": sorted({item["horizon_seconds"] for item in registered}),
        "registered_candidates": registered,
        "rejected_candidates": rejected,
        "models_retrained": False,
        "model_artifacts_loaded": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["registration_report_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    """Register evaluated operational models using local reports."""

    parser = argparse.ArgumentParser(
        description=("Register independently evaluated GeoNex candidates")
    )

    parser.add_argument(
        "--dataset",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--split",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--training-report",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--evaluation-report",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--registry-directory",
        type=Path,
        default=DEFAULT_REGISTRY,
    )

    parser.add_argument(
        "--output",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--acknowledge-local-registration",
        action="store_true",
    )

    args = parser.parse_args()

    if args.output.exists():
        parser.error("Registration report already exists")

    report = register_operational_candidates(
        dataset=load_json(args.dataset),
        split=load_json(args.split),
        training_report_path=args.training_report,
        evaluation_report_path=args.evaluation_report,
        registry_directory=args.registry_directory,
        acknowledge_local_registration=(args.acknowledge_local_registration),
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_json(
        args.output,
        report,
    )

    print(
        json.dumps(
            report,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Registration report:",
        args.output,
    )


if __name__ == "__main__":
    main()
