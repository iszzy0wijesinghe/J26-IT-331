"""Verify model-linked evaluation consistency for operational C3 candidates."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta
from math import isfinite, sqrt
from pathlib import Path
from statistics import fmean
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from components.c3_forecasting.live_data_readiness import (
    validate_forecast_origin,
)
from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
)
from components.c3_forecasting.live_snapshot_service import (
    load_verified_snapshot,
)
from components.c3_forecasting.operational_model_compatibility import (
    OperationalModelManifest,
    Sha256,
    load_operational_manifest,
)
from components.c3_forecasting.operational_model_registry import (
    DEFAULT_REGISTRY_DIRECTORY,
    EVALUATION_FILENAME,
    MANIFEST_FILENAME,
    build_operational_registry_report,
)

VERIFICATION_VERSION = "operational-model-verification-1.0.0"


class EvaluationPolicy(BaseModel):
    """Configurable preliminary model evaluation policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = "1.0.0"

    minimum_scored_examples: int = Field(
        default=30,
        ge=2,
    )

    minimum_coverage: FiniteFloat = Field(
        default=0.90,
        gt=0,
        le=1,
    )

    minimum_baseline_improvement_percent: FiniteFloat = Field(
        default=1.0,
        ge=0,
        le=100,
    )

    maximum_mae: FiniteFloat | None = Field(
        default=None,
        gt=0,
    )


class OperationalEvaluationRow(BaseModel):
    """One declared independent evaluation forecast and outcome."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    forecast_origin: datetime

    target_at: datetime

    predicted_value: FiniteFloat | None = None

    baseline_value: FiniteFloat | None = None

    actual_value: FiniteFloat | None = None

    actual_observation_id: str | None = None

    actual_observed_at: datetime | None = None

    actual_available_at: datetime | None = None

    actual_eligible: bool

    actual_is_estimated: bool


class OperationalEvaluationEvidence(BaseModel):
    """Model-linked preliminary independent evaluation report."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    evaluation_version: Literal["1.0.0"] = "1.0.0"

    evaluation_partition: Literal["INDEPENDENT_TEST"] = "INDEPENDENT_TEST"

    model_contract_sha256: Sha256

    evaluation_completed_at: datetime

    rows: tuple[
        OperationalEvaluationRow,
        ...,
    ] = Field(min_length=1)


def calculate_model_contract_sha256(
    manifest: OperationalModelManifest,
) -> str:
    """Bind an evaluation report to the model contract.

    The evaluation report checksum is excluded here because the
    report itself must be created before its checksum can be
    included in the final manifest.
    """

    payload = manifest.model_dump(
        mode="json",
        exclude={
            "evaluation_report_sha256",
        },
    )

    return canonical_sha256(payload)


def validate_evaluation_evidence(
    *,
    manifest: OperationalModelManifest,
    evidence: OperationalEvaluationEvidence,
) -> None:
    """Validate model identity, chronology and target alignment."""

    expected_contract = calculate_model_contract_sha256(
        manifest,
    )

    if evidence.model_contract_sha256 != expected_contract:
        raise ValueError("Evaluation model contract mismatch")

    completed_at = validate_forecast_origin(
        evidence.evaluation_completed_at,
    )

    if completed_at != validate_forecast_origin(manifest.evaluation_completed_at):
        raise ValueError("Evaluation completion timestamp mismatch")

    training_cutoff = validate_forecast_origin(
        manifest.training_data_cutoff,
    )

    seen_origins = set()
    seen_actual_ids = set()

    for row in evidence.rows:
        origin = validate_forecast_origin(
            row.forecast_origin,
        )

        target_at = validate_forecast_origin(
            row.target_at,
        )

        if origin <= training_cutoff:
            raise ValueError("Evaluation overlaps the training data cutoff")

        if origin in seen_origins:
            raise ValueError("Duplicate evaluation forecast origin")

        seen_origins.add(origin)

        expected_target = origin + timedelta(
            seconds=manifest.horizon_seconds,
        )

        if target_at != expected_target:
            raise ValueError("Evaluation target horizon mismatch")

        if target_at > completed_at:
            raise ValueError("Evaluation target exceeds completion time")

        if row.actual_value is None:
            if row.actual_eligible:
                raise ValueError("Missing actual value cannot be eligible")

            continue

        if (
            row.actual_observation_id is None
            or not row.actual_observation_id.strip()
            or row.actual_observed_at is None
            or row.actual_available_at is None
        ):
            raise ValueError("Actual observation provenance is incomplete")

        actual_observed_at = validate_forecast_origin(
            row.actual_observed_at,
        )

        actual_available_at = validate_forecast_origin(
            row.actual_available_at,
        )

        if actual_observed_at != target_at:
            raise ValueError("Actual observation does not match target time")

        if actual_available_at < actual_observed_at:
            raise ValueError("Actual observation availability is invalid")

        if actual_available_at > completed_at:
            raise ValueError("Actual observation was unavailable at evaluation time")

        if row.actual_observation_id in seen_actual_ids:
            raise ValueError("Duplicate actual observation ID")

        seen_actual_ids.add(row.actual_observation_id)


def calculate_evaluation_metrics(
    evidence: OperationalEvaluationEvidence,
) -> dict[str, Any]:
    """Recompute candidate and baseline metrics on common targets."""

    candidate_errors = []
    baseline_errors = []

    eligible_actual_count = 0
    missing_actual_count = 0
    estimated_actual_count = 0
    ineligible_actual_count = 0
    missing_prediction_count = 0
    missing_baseline_count = 0

    for row in evidence.rows:
        if row.actual_value is None:
            missing_actual_count += 1
            continue

        if row.actual_is_estimated:
            estimated_actual_count += 1
            continue

        if not row.actual_eligible:
            ineligible_actual_count += 1
            continue

        eligible_actual_count += 1

        if row.predicted_value is None:
            missing_prediction_count += 1

        if row.baseline_value is None:
            missing_baseline_count += 1

        if row.predicted_value is None or row.baseline_value is None:
            continue

        candidate_error = row.predicted_value - row.actual_value

        baseline_error = row.baseline_value - row.actual_value

        if not isfinite(candidate_error) or not isfinite(baseline_error):
            raise ValueError("Non-finite evaluation error")

        candidate_errors.append(candidate_error)
        baseline_errors.append(baseline_error)

    total_rows = len(evidence.rows)

    scored_count = len(candidate_errors)

    candidate_mae = None
    candidate_rmse = None
    candidate_bias = None
    baseline_mae = None
    baseline_rmse = None
    improvement = None

    if scored_count:
        candidate_mae = fmean(abs(value) for value in candidate_errors)

        candidate_rmse = sqrt(fmean(value * value for value in candidate_errors))

        candidate_bias = fmean(
            candidate_errors,
        )

        baseline_mae = fmean(abs(value) for value in baseline_errors)

        baseline_rmse = sqrt(fmean(value * value for value in baseline_errors))

        if baseline_mae > 0:
            improvement = (baseline_mae - candidate_mae) / baseline_mae * 100.0

        computed_metrics = (
            candidate_mae,
            candidate_rmse,
            candidate_bias,
            baseline_mae,
            baseline_rmse,
            improvement,
        )

        if any(value is not None and not isfinite(value) for value in computed_metrics):
            raise ValueError("Non-finite calculated evaluation metric")

    return {
        "declared_evaluation_examples": total_rows,
        "eligible_actual_count": eligible_actual_count,
        "missing_actual_count": missing_actual_count,
        "estimated_actual_count": estimated_actual_count,
        "ineligible_actual_count": ineligible_actual_count,
        "missing_prediction_count": missing_prediction_count,
        "missing_baseline_count": missing_baseline_count,
        "common_scored_examples": scored_count,
        "common_target_coverage": (scored_count / total_rows),
        "candidate_mae": candidate_mae,
        "candidate_rmse": candidate_rmse,
        "candidate_bias": candidate_bias,
        "baseline_mae": baseline_mae,
        "baseline_rmse": baseline_rmse,
        "baseline_improvement_percent": improvement,
    }


def evaluate_operational_evidence(
    *,
    manifest: OperationalModelManifest,
    evidence: OperationalEvaluationEvidence,
    policy: EvaluationPolicy | None = None,
) -> dict[str, Any]:
    """Screen report consistency and recomputed evaluation metrics."""

    if policy is None:
        policy = EvaluationPolicy()

    validate_evaluation_evidence(
        manifest=manifest,
        evidence=evidence,
    )

    metrics = calculate_evaluation_metrics(evidence)

    issues = []

    if metrics["common_scored_examples"] < (policy.minimum_scored_examples):
        issues.append("INSUFFICIENT_EVALUATION_EXAMPLES")

    if metrics["common_target_coverage"] < (policy.minimum_coverage):
        issues.append("INSUFFICIENT_EVALUATION_COVERAGE")

    improvement = metrics["baseline_improvement_percent"]

    if improvement is None:
        issues.append("BASELINE_IMPROVEMENT_NOT_ESTABLISHED")

    elif improvement < (policy.minimum_baseline_improvement_percent):
        issues.append("INSUFFICIENT_BASELINE_IMPROVEMENT")

    mae = metrics["candidate_mae"]

    if policy.maximum_mae is not None and (mae is None or mae > policy.maximum_mae):
        issues.append("MAXIMUM_MAE_EXCEEDED")

    passed = not issues

    return {
        "verification_version": VERIFICATION_VERSION,
        "model_id": manifest.model_id,
        "source_origin": manifest.source_origin.value,
        "zone_id": manifest.zone_id,
        "target_sensor_instance_id": (manifest.target_sensor_instance_id),
        "target_family": manifest.target_family,
        "canonical_unit": manifest.target_canonical_unit,
        "horizon_seconds": manifest.horizon_seconds,
        "model_contract_sha256": (calculate_model_contract_sha256(manifest)),
        "evaluation_completed_at": (evidence.evaluation_completed_at.isoformat()),
        "policy": policy.model_dump(mode="json"),
        "status": ("EVALUATION_POLICY_PASSED" if passed else "EVALUATION_POLICY_FAILED"),
        "evaluation_consistency_verified": True,
        "evaluation_policy_passed": passed,
        "actual_golden_provenance_verified": False,
        "training_dataset_verified": False,
        "independent_partition_completeness_verified": False,
        "evaluation_evidence_verified": False,
        "model_artifact_loaded": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "metrics": metrics,
        "issues": issues,
    }


def load_candidate_evidence(
    *,
    directory: Path,
    root: Path,
    expected_manifest_sha256: str,
) -> tuple[
    OperationalModelManifest,
    OperationalEvaluationEvidence,
]:
    """Read and recheck a model-linked evaluation file safely."""

    root = root.resolve()

    if directory.is_symlink():
        raise ValueError("Candidate directory symlink rejected")

    if not directory.resolve().is_relative_to(root):
        raise ValueError("Candidate path outside registry")

    manifest_path = directory / MANIFEST_FILENAME

    evaluation_path = directory / EVALUATION_FILENAME

    for path in (
        manifest_path,
        evaluation_path,
    ):
        if path.is_symlink():
            raise ValueError("Candidate metadata symlink rejected")

        if not path.resolve().is_relative_to(root):
            raise ValueError("Candidate metadata path outside registry")

    manifest = load_operational_manifest(
        manifest_path,
    )

    manifest_sha256 = canonical_sha256(
        manifest.model_dump(mode="json"),
    )

    if manifest_sha256 != expected_manifest_sha256:
        raise ValueError("Candidate manifest changed")

    raw = evaluation_path.read_bytes()

    actual_hash = hashlib.sha256(raw).hexdigest()

    if actual_hash != manifest.evaluation_report_sha256:
        raise ValueError("Candidate evaluation file checksum mismatch")

    evidence = OperationalEvaluationEvidence.model_validate_json(raw)

    return manifest, evidence


def build_registry_verification_report(
    *,
    snapshot: dict[str, Any],
    registry_directory: str | Path = DEFAULT_REGISTRY_DIRECTORY,
    requested_horizon_seconds: int | None = None,
    policy: EvaluationPolicy | None = None,
) -> dict[str, Any]:
    """Verify evaluation consistency for discovered candidates."""

    if policy is None:
        policy = EvaluationPolicy()

    root = Path(registry_directory).resolve()

    registry = build_operational_registry_report(
        snapshot=snapshot,
        registry_directory=root,
        requested_horizon_seconds=requested_horizon_seconds,
    )

    results = []

    for candidate in registry["candidates"]:
        if candidate["status"] != ("AWAITING_EVALUATION_VERIFICATION"):
            continue

        directory = root / candidate["model_directory"]

        try:
            manifest, evidence = load_candidate_evidence(
                directory=directory,
                root=root,
                expected_manifest_sha256=candidate["manifest_sha256"],
            )

            result = evaluate_operational_evidence(
                manifest=manifest,
                evidence=evidence,
                policy=policy,
            )

        except (OSError, ValueError, OverflowError) as error:
            result = {
                "model_id": candidate["model_id"],
                "status": "EVALUATION_EVIDENCE_REJECTED",
                "error": str(error),
                "evaluation_policy_passed": False,
                "evaluation_evidence_verified": False,
                "forecasting_authorized": False,
                "production_approval": False,
            }

        results.append(result)

    passed_count = sum(result["evaluation_policy_passed"] for result in results)

    if not registry["candidate_count"]:
        status = "NO_MODEL_CANDIDATES"

    elif not results:
        status = "NO_CANDIDATES_READY_FOR_EVALUATION"

    elif passed_count == 0:
        status = "NO_CANDIDATES_PASSED_EVALUATION_POLICY"

    else:
        status = "CANDIDATES_AWAITING_PROVENANCE_VERIFICATION"

    report = {
        "verification_version": VERIFICATION_VERSION,
        "status": status,
        "source_origin": snapshot["source_origin"],
        "forecast_origin": snapshot["forecast_origin"],
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "registry_report_sha256": registry["registry_report_sha256"],
        "requested_horizon_seconds": requested_horizon_seconds,
        "candidate_count": registry["candidate_count"],
        "evaluated_candidate_count": len(results),
        "evaluation_policy_passed_count": passed_count,
        "evaluation_policy_failed_count": (len(results) - passed_count),
        "independently_verified_candidate_count": 0,
        "verified_supported_horizons_seconds": [],
        "selected_model_count": 0,
        "loaded_model_count": 0,
        "policy": policy.model_dump(mode="json"),
        "results": results,
        "predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["verification_report_sha256"] = canonical_sha256(report)

    return report


def main(
    argv: list[str] | None = None,
) -> int:
    """Run the preliminary model evaluation verification service."""

    parser = argparse.ArgumentParser(description="Verify operational C3 evaluation evidence")

    parser.add_argument(
        "--snapshot",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--registry-directory",
        type=Path,
        default=DEFAULT_REGISTRY_DIRECTORY,
    )

    parser.add_argument(
        "--horizon-seconds",
        type=int,
        default=None,
    )

    parser.add_argument(
        "--policy",
        type=Path,
        default=None,
    )

    arguments = parser.parse_args(argv)

    try:
        snapshot = load_verified_snapshot(
            arguments.snapshot,
        )

        policy = (
            EvaluationPolicy.model_validate_json(
                arguments.policy.read_text(
                    encoding="utf-8-sig",
                )
            )
            if arguments.policy is not None
            else EvaluationPolicy()
        )

        report = build_registry_verification_report(
            snapshot=snapshot,
            registry_directory=arguments.registry_directory,
            requested_horizon_seconds=(arguments.horizon_seconds),
            policy=policy,
        )

        print(
            json.dumps(
                report,
                indent=4,
            )
        )

        return 0

    except (OSError, ValueError) as error:
        print(
            f"[ERROR] {error}",
            file=sys.stderr,
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
