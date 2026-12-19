"""Discover and inspect versioned C3 operational model candidates."""

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
)
from components.c3_forecasting.live_snapshot_service import (
    load_verified_snapshot,
)
from components.c3_forecasting.operational_model_compatibility import (
    OperationalModelManifest,
    evaluate_model_compatibility,
    load_operational_manifest,
)

OPERATIONAL_REGISTRY_VERSION = "operational-model-registry-1.0.0"

DEFAULT_REGISTRY_DIRECTORY = Path("model_storage/c3/operational")

MANIFEST_FILENAME = "manifest.json"

MODEL_FILENAME = "model.joblib"

EVALUATION_FILENAME = "evaluation_report.json"


def file_sha256(path: str | Path) -> str:
    """Calculate a file checksum without deserializing the file."""

    digest = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for block in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(block)

    return digest.hexdigest()


def inspect_candidate_file(
    *,
    path: Path,
    root: Path,
    expected_sha256: str,
) -> dict[str, Any]:
    """Inspect a local model file without loading executable content."""

    result = {
        "filename": path.name,
        "expected_sha256": expected_sha256,
        "actual_sha256": None,
        "exists": False,
        "checksum_verified": False,
        "status": "FILE_MISSING",
    }

    if path.is_symlink():
        result["status"] = "SYMLINK_REJECTED"

        return result

    if not path.resolve().is_relative_to(root.resolve()):
        result["status"] = "PATH_OUTSIDE_REGISTRY"

        return result

    if not path.exists():
        return result

    result["exists"] = True

    if not path.is_file():
        result["status"] = "NOT_A_REGULAR_FILE"

        return result

    try:
        actual_sha256 = file_sha256(path)

    except OSError:
        result["status"] = "FILE_READ_ERROR"

        return result

    result["actual_sha256"] = actual_sha256

    if actual_sha256 != expected_sha256:
        result["status"] = "CHECKSUM_MISMATCH"

        return result

    result["checksum_verified"] = True
    result["status"] = "CHECKSUM_VERIFIED"

    return result


def discover_manifests(
    registry_directory: str | Path,
) -> tuple[
    list[tuple[Path, OperationalModelManifest]],
    list[dict[str, Any]],
]:
    """Discover manifests using the fixed local storage layout."""

    root = Path(registry_directory).resolve()

    if not root.exists():
        return [], []

    if not root.is_dir():
        raise ValueError("Model registry path is not a directory")

    discovered = []
    rejected = []

    for directory in sorted(
        root.iterdir(),
        key=lambda item: item.name.casefold(),
    ):
        if directory.is_symlink():
            rejected.append(
                {
                    "directory": directory.name,
                    "reason": "SYMLINK_REJECTED",
                }
            )

            continue

        if not directory.is_dir():
            continue

        if not directory.resolve().is_relative_to(root):
            rejected.append(
                {
                    "directory": directory.name,
                    "reason": "PATH_OUTSIDE_REGISTRY",
                }
            )

            continue

        manifest_path = directory / MANIFEST_FILENAME

        if manifest_path.is_symlink():
            rejected.append(
                {
                    "directory": directory.name,
                    "reason": "MANIFEST_SYMLINK_REJECTED",
                }
            )

            continue

        if not manifest_path.is_file():
            rejected.append(
                {
                    "directory": directory.name,
                    "reason": "MANIFEST_MISSING",
                }
            )

            continue

        try:
            manifest = load_operational_manifest(
                manifest_path,
            )

        except (OSError, ValueError) as error:
            rejected.append(
                {
                    "directory": directory.name,
                    "reason": "INVALID_MANIFEST",
                    "error_type": type(error).__name__,
                }
            )

            continue

        if manifest.model_id != directory.name:
            rejected.append(
                {
                    "directory": directory.name,
                    "reason": "MODEL_DIRECTORY_ID_MISMATCH",
                    "manifest_model_id": manifest.model_id,
                }
            )

            continue

        discovered.append((directory, manifest))

    model_id_counts = Counter(manifest.model_id.casefold() for _, manifest in discovered)

    accepted = []

    for directory, manifest in discovered:
        if model_id_counts[manifest.model_id.casefold()] != 1:
            rejected.append(
                {
                    "directory": directory.name,
                    "reason": "DUPLICATE_MODEL_ID",
                    "model_id": manifest.model_id,
                }
            )

            continue

        accepted.append((directory, manifest))

    rejected.sort(
        key=lambda item: (
            item["directory"],
            item["reason"],
        )
    )

    return accepted, rejected


def inspect_model_candidate(
    *,
    directory: Path,
    manifest: OperationalModelManifest,
    snapshot: dict[str, Any],
    registry_root: Path,
    requested_horizon_seconds: int | None = None,
) -> dict[str, Any]:
    """Check candidate metadata and local file integrity."""

    compatibility = evaluate_model_compatibility(
        snapshot=snapshot,
        manifest=manifest,
        requested_horizon_seconds=requested_horizon_seconds,
    )

    artifact = inspect_candidate_file(
        path=directory / MODEL_FILENAME,
        root=registry_root,
        expected_sha256=manifest.model_artifact_sha256,
    )

    evaluation = inspect_candidate_file(
        path=directory / EVALUATION_FILENAME,
        root=registry_root,
        expected_sha256=manifest.evaluation_report_sha256,
    )

    checksums_verified = artifact["checksum_verified"] and evaluation["checksum_verified"]

    metadata_compatible = compatibility["metadata_compatible"]

    if not metadata_compatible:
        status = "METADATA_INCOMPATIBLE"

    elif not checksums_verified:
        status = "CANDIDATE_FILE_CHECK_FAILED"

    else:
        status = "AWAITING_EVALUATION_VERIFICATION"

    return {
        "model_id": manifest.model_id,
        "model_directory": directory.name,
        "source_origin": manifest.source_origin.value,
        "zone_id": manifest.zone_id,
        "target_sensor_instance_id": (manifest.target_sensor_instance_id),
        "target_family": manifest.target_family,
        "target_canonical_unit": (manifest.target_canonical_unit),
        "target_calibration_version": (manifest.target_calibration_version),
        "declared_horizon_seconds": manifest.horizon_seconds,
        "status": status,
        "metadata_compatible": metadata_compatible,
        "compatibility_issues": compatibility["issues"],
        "manifest_sha256": compatibility["manifest_sha256"],
        "compatibility_report_sha256": compatibility["compatibility_report_sha256"],
        "model_artifact": artifact,
        "evaluation_file": evaluation,
        "candidate_file_checksums_verified": (checksums_verified),
        "training_dataset_verified": False,
        "evaluation_evidence_verified": False,
        "model_artifact_loaded": False,
        "model_selected": False,
        "forecasting_authorized": False,
        "production_approval": False,
    }


def summarize_candidate_horizons(
    candidates: list[dict[str, Any]],
    source_origin: str,
) -> list[dict[str, Any]]:
    """Discover declared horizons without claiming validation."""

    grouped = {}

    for candidate in candidates:
        if candidate["source_origin"] != source_origin:
            continue

        key = (
            candidate["zone_id"],
            candidate["target_sensor_instance_id"],
        )

        grouped.setdefault(
            key,
            [],
        ).append(candidate)

    summaries = []

    for key, models in sorted(grouped.items()):
        zone_id, sensor_id = key

        declared_horizons = sorted({model["declared_horizon_seconds"] for model in models})

        metadata_compatible_horizons = sorted(
            {model["declared_horizon_seconds"] for model in models if model["metadata_compatible"]}
        )

        checksum_matched_horizons = sorted(
            {
                model["declared_horizon_seconds"]
                for model in models
                if model["metadata_compatible"] and model["candidate_file_checksums_verified"]
            }
        )

        summaries.append(
            {
                "zone_id": zone_id,
                "sensor_instance_id": sensor_id,
                "candidate_count": len(models),
                "declared_horizons_seconds": declared_horizons,
                "metadata_compatible_horizons_seconds": (metadata_compatible_horizons),
                "checksum_matched_horizons_seconds": (checksum_matched_horizons),
                "verified_supported_horizons_seconds": [],
                "maximum_declared_horizon_seconds": (
                    max(declared_horizons) if declared_horizons else None
                ),
                "maximum_verified_horizon_seconds": None,
            }
        )

    return summaries


def build_operational_registry_report(
    *,
    snapshot: dict[str, Any],
    registry_directory: str | Path = DEFAULT_REGISTRY_DIRECTORY,
    requested_horizon_seconds: int | None = None,
) -> dict[str, Any]:
    """Discover operational candidates without selecting or loading models."""

    evaluate_model_compatibility(
        snapshot=snapshot,
        requested_horizon_seconds=requested_horizon_seconds,
    )

    root = Path(registry_directory).resolve()

    manifests, rejected = discover_manifests(root)

    candidates = []

    for directory, manifest in manifests:
        candidates.append(
            inspect_model_candidate(
                directory=directory,
                manifest=manifest,
                snapshot=snapshot,
                registry_root=root,
                requested_horizon_seconds=(requested_horizon_seconds),
            )
        )

    candidates.sort(
        key=lambda candidate: (
            candidate["source_origin"],
            candidate["zone_id"],
            candidate["target_sensor_instance_id"],
            candidate["declared_horizon_seconds"],
            candidate["model_id"],
        )
    )

    metadata_compatible_count = sum(candidate["metadata_compatible"] for candidate in candidates)

    checksum_verified_count = sum(
        candidate["candidate_file_checksums_verified"] for candidate in candidates
    )

    awaiting_evaluation_count = sum(
        candidate["status"] == "AWAITING_EVALUATION_VERIFICATION" for candidate in candidates
    )

    if not root.exists():
        status = "REGISTRY_NOT_FOUND"

    elif not candidates and rejected:
        status = "NO_VALID_MODEL_MANIFESTS"

    elif not candidates:
        status = "NO_MODEL_CANDIDATES"

    elif metadata_compatible_count == 0:
        status = "NO_METADATA_COMPATIBLE_MODELS"

    elif awaiting_evaluation_count == 0:
        status = "NO_CHECKSUM_VERIFIED_COMPATIBLE_MODELS"

    else:
        status = "CANDIDATES_AWAITING_EVALUATION_VERIFICATION"

    horizon_summaries = summarize_candidate_horizons(
        candidates,
        snapshot["source_origin"],
    )

    report = {
        "operational_registry_version": (OPERATIONAL_REGISTRY_VERSION),
        "status": status,
        "source_origin": snapshot["source_origin"],
        "forecast_origin": snapshot["forecast_origin"],
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "requested_horizon_seconds": requested_horizon_seconds,
        "registry_directory_exists": root.exists(),
        "valid_manifest_count": len(manifests),
        "rejected_manifest_count": len(rejected),
        "candidate_count": len(candidates),
        "metadata_compatible_candidate_count": (metadata_compatible_count),
        "checksum_verified_candidate_count": (checksum_verified_count),
        "awaiting_evaluation_verification_count": (awaiting_evaluation_count),
        "independently_verified_candidate_count": 0,
        "selected_model_count": 0,
        "loaded_model_count": 0,
        "target_horizon_group_count": len(horizon_summaries),
        "target_horizons": horizon_summaries,
        "rejected_manifests": rejected,
        "candidates": candidates,
        "predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["registry_report_sha256"] = canonical_sha256(
        report,
    )

    return report


def main(
    argv: list[str] | None = None,
) -> int:
    """Inspect the local operational model registry."""

    parser = argparse.ArgumentParser(description="Discover C3 operational model candidates")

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

    arguments = parser.parse_args(argv)

    try:
        snapshot = load_verified_snapshot(
            arguments.snapshot,
        )

        report = build_operational_registry_report(
            snapshot=snapshot,
            registry_directory=arguments.registry_directory,
            requested_horizon_seconds=(arguments.horizon_seconds),
        )

        print(
            json.dumps(
                report,
                indent=4,
                ensure_ascii=False,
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
