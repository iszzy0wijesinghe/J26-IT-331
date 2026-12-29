"""Pinned C4 runtime model loading (research and operational)."""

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
    ChampionArtifacts,
    ModelArtifactError,
    load_champion,
)
from components.c4_trust.preprocessing import FeaturePreprocessor
from shared.enums import SourceOrigin

_VALID_ORIGINS = {origin.value for origin in SourceOrigin}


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


def _verify_artifact(
    artifact: ChampionArtifacts,
    *,
    expected_bundle_sha256: str,
) -> tuple[float, str, FeaturePreprocessor]:
    """Shared fail-closed artifact checks for both runtime loaders."""
    metadata = artifact.metadata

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

    return float(threshold), version, preprocessor


def load_research_runtime_model(
    directory: str | Path,
    *,
    expected_bundle_sha256: str,
) -> ResearchRuntimeModel:
    """Load a pinned research model.

    Simulation-only: requires ``production_approved is False`` and a
    functional-only (SYNTHETIC/SIMULATED) dataset audit.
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

    threshold, version, preprocessor = _verify_artifact(
        artifact, expected_bundle_sha256=expected_bundle_sha256,
    )

    return ResearchRuntimeModel(
        model=artifact.model,
        preprocessor=preprocessor,
        threshold=threshold,
        model_version=f"{version}@{expected_bundle_sha256[:16]}",
        bundle_sha256=expected_bundle_sha256,
    )


@dataclass(frozen=True)
class OperationalRuntimeModel:
    """Promoted trust model bound to an explicit origin allowlist.

    Unlike the research runtime this is NOT restricted to SIMULATED
    telemetry: ``allowed_origins`` is the deployment's declared set of
    SourceOrigin values the model may assess. The allowlist is enforced
    per record by the operational worker; it never widens beyond what
    the champion's dataset audit proves it was trained on.
    """

    model: BehaviorModel
    preprocessor: FeaturePreprocessor
    threshold: float
    model_version: str
    bundle_sha256: str
    allowed_origins: frozenset[SourceOrigin]

    def allows_origin(self, source_origin: SourceOrigin) -> bool:
        return source_origin in self.allowed_origins

    def predict_proba_suspicious(self, vector: list[float]) -> float:
        return self.model.predict_proba_suspicious(vector)

    def predict(self, vector: list[float], *, threshold: float = 0.5) -> str:
        return (
            SUSPICIOUS_LABEL
            if self.predict_proba_suspicious(vector) >= threshold
            else TRUSTED_LABEL
        )


def load_operational_runtime_model(
    directory: str | Path,
    *,
    expected_bundle_sha256: str,
    allowed_origins: set[SourceOrigin] | frozenset[SourceOrigin],
) -> OperationalRuntimeModel:
    """Load a PROMOTED champion for operational trust assessment.

    Promotion is deliberately triple-gated and fail-closed:

    1. ``expected_bundle_sha256`` pins the exact artifact bundle — the
       operator must enroll the fingerprint out of band.
    2. ``model_metadata.production_approved`` must be exactly ``True``:
       an explicit human promotion act recorded in the artifact. Every
       trainer writes ``False``; flipping it is a reviewed change that
       also changes the bundle fingerprint.
    3. ``allowed_origins`` declares which SourceOrigin values this
       deployment accepts, and the champion's dataset audit must show
       it was trained ONLY on origins inside that allowlist. A model
       trained on SIMULATED data can never assess PHYSICAL_DEMO records.

    Returns an OperationalRuntimeModel for C4TrustService /
    PostgresC4PacketProcessor wiring.
    """
    if not expected_bundle_sha256:
        raise ModelArtifactError("A trusted bundle fingerprint is required")

    if (
        not allowed_origins
        or not isinstance(allowed_origins, (set, frozenset))
        or not all(isinstance(o, SourceOrigin) for o in allowed_origins)
    ):
        raise ModelArtifactError("Invalid operational origin allowlist")

    artifact = load_champion(
        directory,
        expected_bundle_sha256=expected_bundle_sha256,
    )

    metadata = artifact.metadata

    if metadata.get("production_approved") is not True:
        raise ModelArtifactError("Model is not production-approved")

    audit = metadata.get("dataset_audit")

    if not isinstance(audit, dict) or audit.get("training_input_valid") is not True:
        raise ModelArtifactError("Valid dataset audit required")

    trained_origins = audit.get("source_origin_counts")

    if (
        not isinstance(trained_origins, dict)
        or not trained_origins
        or not set(trained_origins) <= _VALID_ORIGINS
    ):
        raise ModelArtifactError("Invalid dataset provenance")

    trained_set = {SourceOrigin(o) for o in trained_origins}

    if not trained_set <= set(allowed_origins):
        raise ModelArtifactError(
            "Dataset origins exceed the deployment allowlist"
        )

    threshold, version, preprocessor = _verify_artifact(
        artifact, expected_bundle_sha256=expected_bundle_sha256,
    )

    return OperationalRuntimeModel(
        model=artifact.model,
        preprocessor=preprocessor,
        threshold=threshold,
        model_version=f"{version}@{expected_bundle_sha256[:16]}",
        bundle_sha256=expected_bundle_sha256,
        allowed_origins=frozenset(allowed_origins),
    )
