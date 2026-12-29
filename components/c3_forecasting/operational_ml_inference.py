"""Generate development forecasts from registered operational C3 models."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
from datetime import timedelta
from pathlib import Path

import joblib
import numpy as np

from components.c3_forecasting.environmental_ml_training import (
    is_residual_model,
)
from components.c3_forecasting.model_artifacts import (
    runtime_versions,
)
from components.c3_forecasting.operational_independent_evaluator import (
    verify_document_checksum,
)
from components.c3_forecasting.operational_ml_adapter import (
    load_json,
    numeric_value,
    parse_timestamp,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
    write_json,
)
from components.c3_forecasting.operational_model_compatibility import (
    OperationalModelManifest,
    evaluate_model_compatibility,
    validate_snapshot,
)
from components.c3_forecasting.operational_model_registration import (
    REGISTRATION_VERSION,
    registry_canonical_sha256,
)
from components.c3_forecasting.operational_model_registry import (
    discover_manifests,
)
from components.c3_forecasting.operational_model_verification import (
    calculate_model_contract_sha256,
    evaluate_operational_evidence,
    load_candidate_evidence,
)

INFERENCE_VERSION = "operational-ml-inference-1.0.0"

DEFAULT_REGISTRY_DIRECTORY = Path("model_storage/c3/operational")


def sha256_bytes(content: bytes) -> str:
    """Calculate the checksum of exact artifact bytes."""

    return hashlib.sha256(content).hexdigest()


def read_registry_file(
    *,
    directory: Path,
    root: Path,
    filename: str,
) -> bytes:
    """Read a fixed registry file within the trusted registry."""

    allowed_files = {
        "manifest.json",
        "evaluation_report.json",
        "model.joblib",
        "candidate_metadata.json",
        "registration_receipt.json",
    }

    if filename not in allowed_files:
        raise ValueError("Unexpected registry filename")

    if directory.is_symlink():
        raise ValueError("Registry directory symlink rejected")

    directory = directory.resolve()

    root = root.resolve()

    if directory.parent != root:
        raise ValueError("Candidate directory outside registry")

    path = directory / filename

    if path.is_symlink():
        raise ValueError("Registry file symlink rejected")

    if path.resolve().parent != directory:
        raise ValueError("Registry file outside candidate directory")

    if not path.is_file():
        raise ValueError(f"Missing registry file: {filename}")

    return path.read_bytes()


def verify_registered_candidate(
    *,
    directory: Path,
    root: Path,
    manifest: OperationalModelManifest,
) -> tuple[dict, bytes, dict]:
    """Verify registered artifacts before model deserialization."""

    if directory.name != manifest.model_id:
        raise ValueError("Registry model directory identity mismatch")

    receipt_bytes = read_registry_file(
        directory=directory,
        root=root,
        filename="registration_receipt.json",
    )

    receipt = json.loads(receipt_bytes.decode("utf-8"))

    verify_document_checksum(
        receipt,
        "registration_receipt_sha256",
    )

    if receipt["registration_version"] != REGISTRATION_VERSION:
        raise ValueError("Unsupported registration version")

    if receipt["registration_status"] != "REGISTERED_CANDIDATE":
        raise ValueError("Candidate registration status invalid")

    manifest_bytes = read_registry_file(
        directory=directory,
        root=root,
        filename="manifest.json",
    )

    manifest_file_sha256 = sha256_bytes(manifest_bytes)

    manifest_sha256 = registry_canonical_sha256(manifest.model_dump(mode="json"))

    expected = {
        "model_id": manifest.model_id,
        "source_origin": manifest.source_origin.value,
        "zone_id": manifest.zone_id,
        "sensor_instance_id": (manifest.target_sensor_instance_id),
        "horizon_seconds": manifest.horizon_seconds,
        "manifest_file_sha256": manifest_file_sha256,
        "manifest_sha256": manifest_sha256,
        "model_artifact_sha256": (manifest.model_artifact_sha256),
        "evaluation_file_sha256": (manifest.evaluation_report_sha256),
        "model_contract_sha256": (calculate_model_contract_sha256(manifest)),
        "training_dataset_sha256": (manifest.training_dataset_sha256),
        "runtime_versions": runtime_versions(),
    }

    for name, value in expected.items():
        if receipt.get(name) != value:
            raise ValueError(f"Registration receipt mismatch: {name}")

    for name in (
        "forecasting_authorized",
        "automatic_warning_authorized",
        "production_approval",
    ):
        if receipt.get(name) is not False:
            raise ValueError(f"Unexpected candidate authorization: {name}")

    registration_verification = receipt["evaluation_verification"]

    if not registration_verification.get(
        "evaluation_policy_passed",
        False,
    ):
        raise ValueError("Registered evaluation policy did not pass")

    metadata_bytes = read_registry_file(
        directory=directory,
        root=root,
        filename="candidate_metadata.json",
    )

    if sha256_bytes(metadata_bytes) != receipt["candidate_metadata_file_sha256"]:
        raise ValueError("Registered metadata file checksum mismatch")

    metadata = json.loads(metadata_bytes.decode("utf-8"))

    verify_document_checksum(
        metadata,
        "candidate_metadata_sha256",
    )

    if metadata["candidate_metadata_sha256"] != receipt["candidate_metadata_sha256"]:
        raise ValueError("Registered candidate metadata mismatch")

    expected_metadata = {
        "model_id": manifest.model_id,
        "model_name": receipt["model_name"],
        "source_origin": manifest.source_origin.value,
        "zone_id": manifest.zone_id,
        "target_sensor_instance_id": (manifest.target_sensor_instance_id),
        "target_family": manifest.target_family,
        "target_canonical_unit": (manifest.target_canonical_unit),
        "target_calibration_version": (manifest.target_calibration_version),
        "horizon_seconds": manifest.horizon_seconds,
        "registry_sha256": manifest.registry_sha256,
        "readiness_policy_sha256": (manifest.readiness_policy_sha256),
        "feature_config_sha256": (manifest.feature_config_sha256),
        "cross_sensor_config_sha256": (manifest.cross_sensor_config_sha256),
        "training_dataset_sha256": (manifest.training_dataset_sha256),
        "training_split_sha256": (receipt["training_split_sha256"]),
        "model_artifact_sha256": (manifest.model_artifact_sha256),
        "runtime_versions": runtime_versions(),
        "feature_references": [
            reference.model_dump(mode="json") for reference in manifest.feature_references
        ],
    }

    for name, value in expected_metadata.items():
        if metadata.get(name) != value:
            raise ValueError(f"Registered metadata mismatch: {name}")

    # Confirm the registered algorithm is supported.

    is_residual_model(metadata["model_name"])

    evidence_bytes = read_registry_file(
        directory=directory,
        root=root,
        filename="evaluation_report.json",
    )

    if sha256_bytes(evidence_bytes) != manifest.evaluation_report_sha256:
        raise ValueError("Registered evaluation checksum mismatch")

    verified_manifest, evidence = load_candidate_evidence(
        directory=directory,
        root=root,
        expected_manifest_sha256=manifest_sha256,
    )

    if verified_manifest != manifest:
        raise ValueError("Registry manifest identity changed")

    verification = evaluate_operational_evidence(
        manifest=verified_manifest,
        evidence=evidence,
    )

    if verification.get("evaluation_policy_passed") is not True:
        raise ValueError("Independent evidence verification failed")

    model_bytes = read_registry_file(
        directory=directory,
        root=root,
        filename="model.joblib",
    )

    if sha256_bytes(model_bytes) != manifest.model_artifact_sha256:
        raise ValueError("Registered model checksum mismatch")

    return receipt, model_bytes, verification


def prepare_model_inputs(
    *,
    manifest: OperationalModelManifest,
    compatibility: dict,
) -> tuple[np.ndarray, float | None]:
    """Preserve exact model input ordering and missing values."""

    if not compatibility["metadata_compatible"]:
        raise ValueError("Model metadata is incompatible")

    ordered_inputs = compatibility["ordered_inputs"]

    references = manifest.feature_references

    if len(ordered_inputs) != len(references):
        raise ValueError("Model input count mismatch")

    values = []

    persistence_value = None

    for reference, item in zip(
        references,
        ordered_inputs,
        strict=True,
    ):
        if (
            reference.scope != item["scope"]
            or reference.sensor_instance_id != item["sensor_instance_id"]
            or reference.feature_name != item["feature_name"]
        ):
            raise ValueError("Model feature input order mismatch")

        value = numeric_value(item["value"])

        if not reference.allow_missing and not math.isfinite(value):
            raise ValueError("Required model input is missing")

        if (
            reference.scope == "SENSOR"
            and reference.sensor_instance_id == manifest.target_sensor_instance_id
            and reference.feature_name == "latest_value"
            and math.isfinite(value)
        ):
            persistence_value = value

        values.append(value)

    X = np.asarray(
        values,
        dtype=np.float64,
    ).reshape(1, -1)

    if not np.isfinite(X).any():
        raise ValueError("No usable model input values")

    return X, persistence_value


def predict_single_measurement(
    *,
    pipeline,
    X: np.ndarray,
    model_name: str,
    persistence_value: float | None,
) -> float:
    """Predict one future measurement without fitting the model."""

    if X.ndim != 2 or X.shape[0] != 1:
        raise ValueError("Expected exactly one model input row")

    if np.isinf(X).any():
        raise ValueError("Infinite inference feature values")

    residual_model = is_residual_model(model_name)

    if residual_model and (persistence_value is None or not math.isfinite(persistence_value)):
        raise ValueError("Residual model requires a valid persistence value")

    expected_features = getattr(
        pipeline,
        "n_features_in_",
        None,
    )

    if expected_features is not None and expected_features != X.shape[1]:
        raise ValueError("Fitted model input dimension mismatch")

    estimates = np.asarray(
        pipeline.predict(X),
        dtype=np.float64,
    )

    if estimates.shape != (1,):
        raise ValueError("Invalid single prediction dimensions")

    predicted = float(estimates[0])

    if residual_model:
        predicted += float(persistence_value)

    if not math.isfinite(predicted):
        raise ValueError("Model produced a non-finite prediction")

    return predicted


def build_prediction_record(
    *,
    manifest: OperationalModelManifest,
    receipt: dict,
    snapshot: dict,
    predicted_value: float,
    persistence_value: float | None,
) -> dict:
    """Create a timestamped development forecast record."""

    origin = parse_timestamp(snapshot["forecast_origin"])

    target_at = origin + timedelta(seconds=manifest.horizon_seconds)

    identity = {
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "model_id": manifest.model_id,
        "model_artifact_sha256": (manifest.model_artifact_sha256),
        "source_origin": manifest.source_origin.value,
        "zone_id": manifest.zone_id,
        "sensor_instance_id": (manifest.target_sensor_instance_id),
        "forecast_origin": origin.isoformat(),
        "horizon_seconds": manifest.horizon_seconds,
        "target_at": target_at.isoformat(),
    }

    prediction_id = canonical_sha256(identity)

    return {
        "prediction_id": prediction_id,
        **identity,
        "model_name": receipt["model_name"],
        "model_contract_sha256": (receipt["model_contract_sha256"]),
        "registration_receipt_sha256": (receipt["registration_receipt_sha256"]),
        "family": manifest.target_family,
        "canonical_unit": (manifest.target_canonical_unit),
        "calibration_version": (manifest.target_calibration_version),
        "predicted_value": predicted_value,
        "persistence_value": persistence_value,
        "prediction_status": ("DEVELOPMENT_SENSOR_FORECAST"),
        "uncertainty_status": "NOT_CALIBRATED",
        "lower_prediction_bound": None,
        "upper_prediction_bound": None,
        "actual_value": None,
        "actual_reconciled": False,
        "landslide_prediction_generated": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }


def infer_registered_candidate(
    *,
    snapshot: dict,
    directory: Path,
    root: Path,
    manifest: OperationalModelManifest,
    requested_horizon_seconds: int | None,
    trust_local_models: bool,
) -> dict:
    """Execute one compatible development model."""

    compatibility = evaluate_model_compatibility(
        snapshot=snapshot,
        manifest=manifest,
        requested_horizon_seconds=(requested_horizon_seconds),
    )

    result = {
        "model_id": manifest.model_id,
        "source_origin": manifest.source_origin.value,
        "zone_id": manifest.zone_id,
        "sensor_instance_id": (manifest.target_sensor_instance_id),
        "family": manifest.target_family,
        "horizon_seconds": manifest.horizon_seconds,
        "status": "INCOMPATIBLE",
        "metadata_compatible": (compatibility["metadata_compatible"]),
        "model_artifact_verified": False,
        "evaluation_evidence_verified": False,
        "model_artifact_loaded": False,
        "prediction_generated": False,
        "prediction": None,
        "issues": list(compatibility["issues"]),
        "production_approval": False,
    }

    if not compatibility["metadata_compatible"]:
        return result

    try:
        receipt, model_bytes, verification = verify_registered_candidate(
            directory=directory,
            root=root,
            manifest=manifest,
        )

        result["model_artifact_verified"] = True

        result["evaluation_evidence_verified"] = verification["evaluation_policy_passed"]

        if parse_timestamp(receipt["registered_at"]) > parse_timestamp(snapshot["forecast_origin"]):
            raise ValueError("Model registration occurred after forecast origin")

        X, persistence_value = prepare_model_inputs(
            manifest=manifest,
            compatibility=compatibility,
        )

        if not trust_local_models:
            result["status"] = "AWAITING_LOCAL_MODEL_TRUST"

            result["issues"].append("LOCAL_MODEL_TRUST_NOT_GRANTED")

            return result

        # Only deserialize explicitly trusted local
        # Joblib artifacts after all integrity checks.

        pipeline = joblib.load(io.BytesIO(model_bytes))

        result["model_artifact_loaded"] = True

        predicted_value = predict_single_measurement(
            pipeline=pipeline,
            X=X,
            model_name=receipt["model_name"],
            persistence_value=persistence_value,
        )

        prediction = build_prediction_record(
            manifest=manifest,
            receipt=receipt,
            snapshot=snapshot,
            predicted_value=predicted_value,
            persistence_value=persistence_value,
        )

        result["status"] = "DEVELOPMENT_PREDICTION_GENERATED"

        result["prediction_generated"] = True

        result["prediction"] = prediction

    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        EOFError,
        ArithmeticError,
    ) as error:
        result["status"] = "INFERENCE_FAILED"

        result["issues"].append(str(error))

    return result


def build_operational_inference_report(
    *,
    snapshot: dict,
    registry_directory: str | Path = (DEFAULT_REGISTRY_DIRECTORY),
    requested_horizon_seconds: int | None = None,
    trust_local_models: bool = False,
    allowed_model_ids: set[str] | None = None,
) -> dict:
    """Discover, verify and execute compatible local candidates."""

    validate_snapshot(snapshot)

    if requested_horizon_seconds is not None and (
        isinstance(requested_horizon_seconds, bool)
        or not isinstance(requested_horizon_seconds, int)
        or requested_horizon_seconds <= 0
    ):
        raise ValueError("Invalid requested horizon")

    registry_directory = Path(registry_directory)

    manifests, rejected = discover_manifests(registry_directory)

    if allowed_model_ids is not None:
        manifests = [
            (directory, manifest)
            for directory, manifest in manifests
            if manifest.model_id in allowed_model_ids
        ]

    results = []

    for directory, manifest in manifests:
        result = infer_registered_candidate(
            snapshot=snapshot,
            directory=directory,
            root=registry_directory,
            manifest=manifest,
            requested_horizon_seconds=(requested_horizon_seconds),
            trust_local_models=trust_local_models,
        )

        results.append(result)

    predictions = [result["prediction"] for result in results if result["prediction_generated"]]

    predictions.sort(
        key=lambda prediction: (
            prediction["zone_id"],
            prediction["sensor_instance_id"],
            prediction["horizon_seconds"],
            prediction["model_id"],
        )
    )

    if predictions:
        status = "DEVELOPMENT_FORECASTS_GENERATED"

    elif not manifests:
        status = "NO_REGISTERED_MODEL_CANDIDATES"

    elif any(result["status"] == "AWAITING_LOCAL_MODEL_TRUST" for result in results):
        status = "AWAITING_LOCAL_MODEL_TRUST"

    else:
        status = "NO_ELIGIBLE_MODEL_PREDICTIONS"

    report = {
        "inference_version": INFERENCE_VERSION,
        "status": status,
        "source_origin": snapshot["source_origin"],
        "forecast_origin": snapshot["forecast_origin"],
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "requested_horizon_seconds": (requested_horizon_seconds),
        "registered_model_count": len(manifests),
        "rejected_manifest_count": len(rejected),
        "metadata_compatible_model_count": sum(result["metadata_compatible"] for result in results),
        "verified_model_count": sum(
            result["model_artifact_verified"] and result["evaluation_evidence_verified"]
            for result in results
        ),
        "loaded_model_count": sum(result["model_artifact_loaded"] for result in results),
        "prediction_count": len(predictions),
        "generated_horizons_seconds": sorted(
            {prediction["horizon_seconds"] for prediction in predictions}
        ),
        "rejected_manifests": rejected,
        "candidate_results": results,
        "predictions": predictions,
        "predictions_generated": bool(predictions),
        "development_forecasts_only": True,
        "models_retrained": False,
        "champion_selection_completed": False,
        "landslide_predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["inference_report_sha256"] = canonical_sha256(report)

    return report


def main() -> None:
    """Execute operational development inference from a snapshot."""

    parser = argparse.ArgumentParser(
        description=("Generate GeoNex operational development forecasts")
    )

    parser.add_argument(
        "--snapshot",
        required=True,
        type=Path,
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
        "--output",
        required=True,
        type=Path,
    )

    parser.add_argument(
        "--trust-local-models",
        action="store_true",
    )

    args = parser.parse_args()

    if args.output.exists():
        parser.error("Inference report already exists")

    report = build_operational_inference_report(
        snapshot=load_json(args.snapshot),
        registry_directory=args.registry_directory,
        requested_horizon_seconds=(args.horizon_seconds),
        trust_local_models=args.trust_local_models,
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    write_json(
        args.output,
        report,
    )

    summary = {
        name: value
        for name, value in report.items()
        if name
        not in (
            "candidate_results",
            "predictions",
            "rejected_manifests",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Operational inference report:",
        args.output,
    )


if __name__ == "__main__":
    main()
