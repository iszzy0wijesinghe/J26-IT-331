
"""Versioned and trusted model artifacts for GeoNex C3."""

import hmac
import json
import platform
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import joblib
import numpy as np
import sklearn

from components.c3_forecasting.dataset_exporter import (
    sha256_file,
    write_json,
)
from components.c3_forecasting.ml_forecasting import (
    FittedMLModel,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)


ARTIFACT_VERSION = "1.0.0"

MODEL_FILENAME = "model.joblib"

MANIFEST_FILENAME = "manifest.json"


class ModelIntegrityError(ValueError):
    """Raised when an artifact fails integrity checks."""


class ModelCompatibilityError(ValueError):
    """Raised when a model is incompatible."""


@dataclass(frozen=True, slots=True)
class ModelArtifactReference:
    """Reference to a stored candidate model."""

    artifact_id: str

    directory: Path

    manifest_path: Path

    model_path: Path

    manifest_sha256: str

    model_sha256: str


def runtime_versions() -> dict[str, str]:
    """Record runtime dependency versions."""

    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "joblib": joblib.__version__,
    }


def group_metadata(
    model: FittedMLModel,
) -> dict:

    metadata = asdict(model.group)

    metadata["source_origin"] = (
        model.group.source_origin.value
    )

    return metadata


def validate_digest(
    digest: str,
) -> None:

    if not isinstance(digest, str):
        raise ModelIntegrityError(
            "SHA-256 digest must be a string"
        )

    if not re.fullmatch(
        r"[0-9a-f]{64}",
        digest,
    ):
        raise ModelIntegrityError(
            "Invalid SHA-256 digest"
        )


class ModelArtifactStore:
    """Persist fitted C3 models without automatic approval."""

    def __init__(
        self,
        root_directory: str | Path,
    ) -> None:

        self.root_directory = Path(
            root_directory
        )

    def save(
        self,
        model: FittedMLModel,
        *,
        experiment_id: str,
        data_purpose: str,
        validation_summary: dict,
        test_summary: dict,
    ) -> ModelArtifactReference:
        """Save a fitted research candidate."""

        if not experiment_id.strip():
            raise ValueError(
                "Experiment ID cannot be empty"
            )

        if data_purpose not in {
            "DEVELOPMENT_TEST",
            "RESEARCH",
            "VALIDATED_FIELD",
        }:
            raise ValueError(
                "Invalid artifact data purpose"
            )

        if (
            model.sklearn_version
            != sklearn.__version__
            or model.numpy_version
            != np.__version__
        ):
            raise ModelCompatibilityError(
                "Model training dependencies do not match runtime"
            )

        artifact_id = uuid4().hex

        self.root_directory.mkdir(
            parents=True,
            exist_ok=True,
        )

        directory = (
            self.root_directory / artifact_id
        )

        directory.mkdir(
            exist_ok=False
        )

        model_path = directory / MODEL_FILENAME

        manifest_path = (
            directory / MANIFEST_FILENAME
        )

        joblib.dump(
            model,
            model_path,
            compress=3,
        )

        model_digest = sha256_file(
            model_path
        )

        metadata = {
            "artifact_version": ARTIFACT_VERSION,

            "artifact_id": artifact_id,

            "experiment_id": experiment_id,

            "created_at": (
                datetime.now(UTC).isoformat()
            ),

            "data_purpose": data_purpose,

            "model_name": model.model_name,

            "model_version": model.model_version,

            "group": group_metadata(model),

            "feature_columns": list(
                model.feature_columns
            ),

            "feature_count": len(
                model.feature_columns
            ),

            "training_examples": (
                model.training_examples
            ),

            "training_origins": (
                model.training_origins
            ),

            "minimum": model.minimum,

            "maximum": model.maximum,

            "training_config": (
                model.config.model_dump(
                    mode="json"
                )
            ),

            "runtime_versions": runtime_versions(),

            "validation_summary": validation_summary,

            "independent_test_summary": test_summary,

            "model_file": MODEL_FILENAME,

            "model_sha256": model_digest,

            "artifact_status": "RESEARCH_CANDIDATE",

            "production_approval": False,
        }

        # The manifest is written last. Directories
        # without a manifest are incomplete artifacts.

        write_json(
            manifest_path,
            metadata,
        )

        manifest_digest = sha256_file(
            manifest_path
        )

        return ModelArtifactReference(
            artifact_id=artifact_id,
            directory=directory,
            manifest_path=manifest_path,
            model_path=model_path,
            manifest_sha256=manifest_digest,
            model_sha256=model_digest,
        )

    def verify(
        self,
        artifact_id: str,
        *,
        expected_manifest_sha256: str,
    ) -> dict:
        """Verify an artifact against a trusted manifest hash."""

        if not re.fullmatch(
            r"[0-9a-f]{32}",
            artifact_id,
        ):
            raise ModelIntegrityError(
                "Invalid artifact ID"
            )

        validate_digest(
            expected_manifest_sha256
        )

        directory = (
            self.root_directory / artifact_id
        )

        manifest_path = (
            directory / MANIFEST_FILENAME
        )

        model_path = (
            directory / MODEL_FILENAME
        )

        if (
            directory.is_symlink()
            or manifest_path.is_symlink()
            or model_path.is_symlink()
        ):
            raise ModelIntegrityError(
                "Artifact symbolic links are unsupported"
            )

        if (
            not manifest_path.is_file()
            or not model_path.is_file()
        ):
            raise ModelIntegrityError(
                "Model artifact is incomplete"
            )

        manifest_digest = sha256_file(
            manifest_path
        )

        if not hmac.compare_digest(
            manifest_digest,
            expected_manifest_sha256,
        ):
            raise ModelIntegrityError(
                "Manifest checksum mismatch"
            )

        metadata = json.loads(
            manifest_path.read_text(
                encoding="utf-8"
            )
        )

        if (
            metadata.get("artifact_version")
            != ARTIFACT_VERSION
        ):
            raise ModelCompatibilityError(
                "Unsupported artifact version"
            )

        if metadata.get("artifact_id") != artifact_id:
            raise ModelIntegrityError(
                "Artifact identity mismatch"
            )

        if metadata.get("model_file") != MODEL_FILENAME:
            raise ModelIntegrityError(
                "Unexpected model filename"
            )

        expected_model_digest = metadata.get(
            "model_sha256"
        )

        validate_digest(
            expected_model_digest
        )

        actual_model_digest = sha256_file(
            model_path
        )

        if not hmac.compare_digest(
            actual_model_digest,
            expected_model_digest,
        ):
            raise ModelIntegrityError(
                "Model checksum mismatch"
            )

        if (
            metadata.get("production_approval")
            is not False
        ):
            raise ModelIntegrityError(
                "Research artifact has invalid approval status"
            )

        return metadata

    def load(
        self,
        artifact_id: str,
        *,
        expected_manifest_sha256: str,
        registry: SensorRegistry,
        trusted_source: bool = False,
    ) -> FittedMLModel:
        """Load only explicitly trusted local model artifacts.

        Never use this method to load untrusted
        downloaded or externally supplied Joblib files.
        """

        if trusted_source is not True:
            raise PermissionError(
                "Model loading requires a trusted source"
            )

        metadata = self.verify(
            artifact_id,
            expected_manifest_sha256=(
                expected_manifest_sha256
            ),
        )

        if (
            metadata.get("runtime_versions")
            != runtime_versions()
        ):
            raise ModelCompatibilityError(
                "Model runtime dependency versions differ"
            )

        if (
            metadata["group"]["registry_version"]
            != registry.version
        ):
            raise ModelCompatibilityError(
                "Model registry version mismatch"
            )

        family = registry.get_family(
            metadata["group"]["family"]
        )

        if (
            family.canonical_unit
            != metadata["group"]["canonical_unit"]
        ):
            raise ModelCompatibilityError(
                "Measurement unit mismatch"
            )

        if (
            family.minimum != metadata["minimum"]
            or family.maximum != metadata["maximum"]
        ):
            raise ModelCompatibilityError(
                "Measurement bounds mismatch"
            )

        model_path = (
            self.root_directory
            / artifact_id
            / MODEL_FILENAME
        )

        # Deserialization is safe only within the
        # explicitly trusted artifact environment.

        model = joblib.load(model_path)

        if not isinstance(
            model,
            FittedMLModel,
        ):
            raise ModelCompatibilityError(
                "Unexpected serialized model type"
            )

        if (
            model.model_name
            != metadata["model_name"]
            or model.model_version
            != metadata["model_version"]
        ):
            raise ModelIntegrityError(
                "Model identity differs from manifest"
            )

        if group_metadata(model) != metadata["group"]:
            raise ModelIntegrityError(
                "Model group differs from manifest"
            )

        if (
            list(model.feature_columns)
            != metadata["feature_columns"]
        ):
            raise ModelIntegrityError(
                "Model feature schema differs from manifest"
            )

        if (
            model.config.model_dump(mode="json")
            != metadata["training_config"]
        ):
            raise ModelIntegrityError(
                "Training configuration mismatch"
            )

        if (
            model.training_examples
            != metadata["training_examples"]
            or model.training_origins
            != metadata["training_origins"]
        ):
            raise ModelIntegrityError(
                "Training sample metadata mismatch"
            )

        return model
