"""Trusted model artifact storage for C4 behavioral models (Part 6).

Artifacts are plain JSON (no pickle/joblib — avoids arbitrary-code
execution on load and removes the joblib dependency). Each artifact set
lives in a directory::

    models/c4/
      champion_model.json       model weights (kind-specific)
      preprocessing.json        fitted FeaturePreprocessor
      feature_schema.json       feature schema metadata
      model_metadata.json       versions, metrics, integrity digest
      evaluation_results.json   train/val/test metrics

Integrity: ``model_metadata.json`` contains ``artifact_sha256`` — the
SHA-256 of the canonical JSON of {champion_model, preprocessing,
feature_schema}. ``load_champion`` recomputes and rejects tampered or
incomplete artifact sets. Only artifacts written by ``save_champion``
are considered trusted; there is no support for loading arbitrary
user-supplied files.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from components.c4_trust.behavior_model import (
    MODEL_FORMAT_VERSION,
    BehaviorModel,
    load_model,
)
from components.c4_trust.behavioral_features import (
    CATEGORICAL_FEATURES,
    FEATURE_SCHEMA_VERSION,
    NUMERIC_FEATURES,
)
from components.c4_trust.preprocessing import (
    PREPROCESSING_VERSION,
    FeaturePreprocessor,
)


class ModelArtifactError(Exception):
    """Raised when a model artifact is missing, invalid or tampered."""


REQUIRED_FILES = (
    "champion_model.json",
    "preprocessing.json",
    "feature_schema.json",
    "model_metadata.json",
)


def _canonical_json(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _artifact_digest(
    model_data: dict[str, Any],
    prep_data: dict[str, Any],
    schema_data: dict[str, Any],
) -> str:
    payload = {
        "champion_model": model_data,
        "preprocessing": prep_data,
        "feature_schema": schema_data,
    }
    return hashlib.sha256(_canonical_json(payload)).hexdigest()



MAX_MODEL_FILE_BYTES = 8 * 1024 * 1024


def _read_bundle(directory: Path) -> dict[str, bytes]:
    files = {}

    for name in REQUIRED_FILES:
        try:
            with (directory / name).open("rb") as handle:
                content = handle.read(MAX_MODEL_FILE_BYTES + 1)
        except OSError as exc:
            raise ModelArtifactError(
                f"Missing or unreadable model file: {name}"
            ) from exc

        if len(content) > MAX_MODEL_FILE_BYTES:
            raise ModelArtifactError(f"Model file too large: {name}")

        files[name] = content

    return files


def _bundle_digest(files: dict[str, bytes]) -> str:
    hashes = {
        name: hashlib.sha256(content).hexdigest()
        for name, content in files.items()
    }

    return hashlib.sha256(_canonical_json(hashes)).hexdigest()


def model_bundle_sha256(directory: str | Path) -> str:
    """Compute an artifact bundle fingerprint for trusted enrollment."""
    return _bundle_digest(_read_bundle(Path(directory)))


@dataclass(frozen=True)
class ChampionArtifacts:
    model: BehaviorModel
    preprocessor: FeaturePreprocessor
    metadata: dict[str, Any]
    directory: Path


def save_champion(
    directory: str | Path,
    *,
    model: BehaviorModel,
    model_data: dict[str, Any],
    preprocessor: FeaturePreprocessor,
    metadata: dict[str, Any],
    evaluation_results: dict[str, Any] | None = None,
) -> Path:
    """Write a complete, integrity-protected champion artifact set."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)

    schema_data = {
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "preprocessing_version": PREPROCESSING_VERSION,
        "model_format_version": MODEL_FORMAT_VERSION,
        "numeric_features": list(NUMERIC_FEATURES),
        "categorical_features": list(CATEGORICAL_FEATURES),
    }

    digest = _artifact_digest(model_data, preprocessor.to_dict(), schema_data)
    metadata = dict(metadata)
    metadata["artifact_sha256"] = digest
    metadata["feature_schema_version"] = FEATURE_SCHEMA_VERSION
    metadata["preprocessing_version"] = PREPROCESSING_VERSION
    metadata["model_format_version"] = MODEL_FORMAT_VERSION

    _write_json(directory / "champion_model.json", model_data)
    _write_json(directory / "preprocessing.json", preprocessor.to_dict())
    _write_json(directory / "feature_schema.json", schema_data)
    _write_json(directory / "model_metadata.json", metadata)
    if evaluation_results is not None:
        _write_json(directory / "evaluation_results.json", evaluation_results)
    return directory


def load_champion(
    directory: str | Path,
    *,
    expected_bundle_sha256: str | None = None,
) -> ChampionArtifacts:
    """Load and verify a champion artifact set. Fails closed on any defect."""
    directory = Path(directory)
    files = _read_bundle(directory)

    if expected_bundle_sha256 is not None:
        if (
            not isinstance(expected_bundle_sha256, str)
            or len(expected_bundle_sha256) != 64
            or any(c not in "0123456789abcdef" for c in expected_bundle_sha256)
        ):
            raise ModelArtifactError("Invalid pinned bundle fingerprint")

        if _bundle_digest(files) != expected_bundle_sha256:
            raise ModelArtifactError("Pinned bundle fingerprint mismatch")

    # Deserialize exactly the bytes that were verified.
    try:
        model_data = json.loads(files["champion_model.json"])
        prep_data = json.loads(files["preprocessing.json"])
        schema_data = json.loads(files["feature_schema.json"])
        metadata = json.loads(files["model_metadata.json"])
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ModelArtifactError("Invalid model artifact JSON") from exc

    if not all(
        isinstance(value, dict)
        for value in (model_data, prep_data, schema_data, metadata)
    ):
        raise ModelArtifactError("Invalid artifact structure")

    # Schema compatibility checks.
    if schema_data.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
        raise ModelArtifactError("feature schema version mismatch")
    if schema_data.get("numeric_features") != list(NUMERIC_FEATURES):
        raise ModelArtifactError("numeric feature list mismatch")
    if prep_data.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
        raise ModelArtifactError("preprocessing schema version mismatch")
    if model_data.get("format") != MODEL_FORMAT_VERSION:
        raise ModelArtifactError("unsupported model format")

    # Integrity check.
    expected = metadata.get("artifact_sha256")
    actual = _artifact_digest(model_data, prep_data, schema_data)
    if not expected or expected != actual:
        raise ModelArtifactError("artifact integrity check failed")

    try:
        model = load_model(model_data)
        preprocessor = FeaturePreprocessor.from_dict(prep_data)
    except Exception as exc:
        raise ModelArtifactError(f"artifact deserialization failed: {exc}") from exc

    if not preprocessor.fitted:
        raise ModelArtifactError("preprocessor artifact is not fitted")

    return ChampionArtifacts(
        model=model,
        preprocessor=preprocessor,
        metadata=metadata,
        directory=directory,
    )


def _write_json(path: Path, data: Any) -> None:
    path.write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
