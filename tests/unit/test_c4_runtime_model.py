"""Pinned research runtime model verification tests."""

import json

import pytest

from components.c4_trust.behavior_model import LogisticRegressionModel
from components.c4_trust.behavioral_features import (
    FEATURE_SCHEMA_VERSION,
    NUMERIC_FEATURES,
)
from components.c4_trust.model_registry import (
    ModelArtifactError,
    model_bundle_sha256,
    save_champion,
)
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.runtime_model import load_research_runtime_model
from shared.enums import SourceOrigin


@pytest.fixture
def bundle(tmp_path):
    path = tmp_path / "research-model"

    features = {name: 0.0 for name in NUMERIC_FEATURES}
    features["operating_mode"] = "IDLE"
    features["schema_version"] = FEATURE_SCHEMA_VERSION

    preprocessor = FeaturePreprocessor().fit([features, features])

    model = LogisticRegressionModel(epochs=10).fit(
        [
            [0.0] * preprocessor.vector_size,
            [1.0] * preprocessor.vector_size,
        ],
        [0, 1],
    )

    save_champion(
        path,
        model=model,
        model_data=model.to_dict(),
        preprocessor=preprocessor,
        metadata={
            "model_version": "research-test/1.0",
            "threshold": 0.3,
            "production_approved": False,
            "dataset_audit": {
                "functional_only": True,
                "training_input_valid": True,
                "source_origin_counts": {"SIMULATED": 100},
            },
        },
    )

    return path


def change_metadata(path, key, value):
    file = path / "model_metadata.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    data[key] = value
    file.write_text(json.dumps(data), encoding="utf-8")


def test_pinned_runtime_model_loads(bundle):
    fingerprint = model_bundle_sha256(bundle)

    model = load_research_runtime_model(
        bundle,
        expected_bundle_sha256=fingerprint,
    )

    assert model.threshold == 0.3
    assert model.bundle_sha256 == fingerprint
    assert model.allows_origin(SourceOrigin.SIMULATED)
    assert not model.allows_origin(SourceOrigin.PHYSICAL_DEMO)
    assert not model.allows_origin(SourceOrigin.EXTERNAL)
    assert not model.allows_origin(SourceOrigin.SYNTHETIC)


@pytest.mark.parametrize(
    ("key", "value"),
    [("threshold", 0.9), ("production_approved", True)],
)
def test_pinned_model_rejects_metadata_tampering(bundle, key, value):
    fingerprint = model_bundle_sha256(bundle)

    change_metadata(bundle, key, value)

    with pytest.raises(ModelArtifactError, match="fingerprint mismatch"):
        load_research_runtime_model(
            bundle,
            expected_bundle_sha256=fingerprint,
        )


@pytest.mark.parametrize("threshold", [True, -0.1, 1.5])
def test_runtime_loader_rejects_invalid_threshold(bundle, threshold):
    change_metadata(bundle, "threshold", threshold)

    with pytest.raises(ModelArtifactError, match="Invalid behavioral threshold"):
        load_research_runtime_model(
            bundle,
            expected_bundle_sha256=model_bundle_sha256(bundle),
        )


def test_runtime_loader_rejects_unknown_provenance(bundle):
    change_metadata(
        bundle,
        "dataset_audit",
        {
            "functional_only": False,
            "training_input_valid": True,
            "source_origin_counts": {"EXTERNAL": 100},
        },
    )

    with pytest.raises(ModelArtifactError, match="provenance"):
        load_research_runtime_model(
            bundle,
            expected_bundle_sha256=model_bundle_sha256(bundle),
        )


def test_runtime_loader_requires_trusted_fingerprint(bundle):
    with pytest.raises(ModelArtifactError, match="fingerprint"):
        load_research_runtime_model(
            bundle,
            expected_bundle_sha256="",
        )
