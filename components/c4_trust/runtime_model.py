"""Pinned, simulation-only C4 runtime model loading."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from components.c4_trust.behavior_model import (
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
    BehaviorModel,
)
from components.c4_trust.behavioral_features import NUMERIC_FEATURES
from components.c4_trust.model_registry import (
    ModelArtifactError,
    load_champion,
)
from components.c4_trust.preprocessing import FeaturePreprocessor
from shared.enums import SourceOrigin


@dataclass(frozen=True)
class ResearchRuntimeModel:
    model: BehaviorModel
    preprocessor: FeaturePreprocessor
    threshold: float
    model_version: str
    bundle_sha256: str

    def allows_origin(self, source_origin: SourceOrigin) -> bool:
        return source_origin is SourceOrigin.SIMULATED

    def predict_proba_suspicious(self, vector: list[float]) -> float:
        return self.model.predict_proba_suspicious(vector)

    def predict(self, vector: list[float], *, threshold: float = 0.5) -> str:
        return (
            SUSPICIOUS_LABEL
            if self.predict_proba_suspicious(vector) >= threshold
            else TRUSTED_LABEL
        )


def load_research_runtime_model(
    directory: str | Path,
    *,
    expected_bundle_sha256: str,
) -> ResearchRuntimeModel:
    """Load a pinned research model.

    Operational production approval is intentionally not supported here.
    """
    if not expected_bundle_sha256:
        raise ModelArtifactError("A trusted bundle fingerprint is required")

    artifact = load_champion(
        directory,
        expected_bundle_sha256=expected_bundle_sha256,
    )

    metadata = artifact.metadata

    if metadata.get("production_approved") is not False:
        raise ModelArtifactError("Expected a research-only model")

    audit = metadata.get("dataset_audit")

    if (
        not isinstance(audit, dict)
        or audit.get("functional_only") is not True
        or audit.get("training_input_valid") is not True
        or set(audit.get("source_origin_counts", {})) != {"SIMULATED"}
    ):
        raise ModelArtifactError("Simulated dataset provenance required")

    threshold = metadata.get("threshold")

    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not math.isfinite(threshold)
        or not 0 <= threshold <= 1
    ):
        raise ModelArtifactError("Invalid behavioral threshold")

    version = metadata.get("model_version")

    if not isinstance(version, str) or not version.strip():
        raise ModelArtifactError("Missing model version")

    preprocessor = artifact.preprocessor

    for stats in (
        preprocessor.medians,
        preprocessor.means,
        preprocessor.stds,
    ):
        if set(stats) != set(NUMERIC_FEATURES):
            raise ModelArtifactError("Incomplete preprocessing parameters")

        if not all(math.isfinite(value) for value in stats.values()):
            raise ModelArtifactError("Nonfinite preprocessing parameters")

    if any(value <= 0 for value in preprocessor.stds.values()):
        raise ModelArtifactError("Invalid preprocessing scale")

    try:
        score = artifact.model.predict_proba_suspicious(
            [0.0] * preprocessor.vector_size
        )

        if (
            isinstance(score, bool)
            or not math.isfinite(score)
            or not 0 <= score <= 1
        ):
            raise ValueError("Invalid model output")

    except Exception as exc:
        raise ModelArtifactError("Model inference smoke test failed") from exc

    return ResearchRuntimeModel(
        model=artifact.model,
        preprocessor=preprocessor,
        threshold=float(threshold),
        model_version=f"{version}@{expected_bundle_sha256[:16]}",
        bundle_sha256=expected_bundle_sha256,
    )
