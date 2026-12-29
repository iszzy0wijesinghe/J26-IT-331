"""Operational (promoted) trust runtime model loading tests."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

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
from components.c4_trust.operational_worker import (
    build_operational_processor,
)
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.runtime_model import (
    OperationalRuntimeModel,
    load_operational_runtime_model,
    load_research_runtime_model,
)
from shared.enums import SourceOrigin


def _ca_certificate():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-ca")])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now.replace(year=now.year + 1))
        .sign(key, hashes.SHA256())
    )


@pytest.fixture
def promoted_bundle(tmp_path):
    path = tmp_path / "operational-model"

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
            "model_version": "operational-test/1.0",
            "threshold": 0.4,
            "production_approved": True,
            "dataset_audit": {
                "functional_only": False,
                "training_input_valid": True,
                "source_origin_counts": {
                    "SIMULATED": 60,
                    "PHYSICAL_DEMO": 40,
                },
            },
        },
    )
    return path


def _edit_metadata(path, key, value):
    file = path / "model_metadata.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    data[key] = value
    file.write_text(json.dumps(data), encoding="utf-8")


def test_operational_model_loads_within_allowlist(promoted_bundle):
    fingerprint = model_bundle_sha256(promoted_bundle)

    runtime = load_operational_runtime_model(
        promoted_bundle,
        expected_bundle_sha256=fingerprint,
        allowed_origins={SourceOrigin.SIMULATED, SourceOrigin.PHYSICAL_DEMO},
    )

    assert isinstance(runtime, OperationalRuntimeModel)
    assert runtime.threshold == 0.4
    assert runtime.bundle_sha256 == fingerprint
    assert runtime.allows_origin(SourceOrigin.SIMULATED)
    assert runtime.allows_origin(SourceOrigin.PHYSICAL_DEMO)
    assert not runtime.allows_origin(SourceOrigin.SYNTHETIC)
    assert not runtime.allows_origin(SourceOrigin.EXTERNAL)


def test_operational_model_rejects_unpromoted(promoted_bundle):
    _edit_metadata(promoted_bundle, "production_approved", False)

    with pytest.raises(ModelArtifactError, match="production-approved"):
        load_operational_runtime_model(
            promoted_bundle,
            expected_bundle_sha256=model_bundle_sha256(promoted_bundle),
            allowed_origins={SourceOrigin.SIMULATED},
        )


def test_operational_model_rejects_narrow_allowlist(promoted_bundle):
    """A model trained on PHYSICAL_DEMO cannot run SIMULATED-only."""
    with pytest.raises(ModelArtifactError, match="allowlist"):
        load_operational_runtime_model(
            promoted_bundle,
            expected_bundle_sha256=model_bundle_sha256(promoted_bundle),
            allowed_origins={SourceOrigin.SIMULATED},
        )


def test_operational_model_rejects_empty_allowlist(promoted_bundle):
    for bad in (set(), {"SIMULATED"}, {SourceOrigin.SIMULATED, "X"}):
        with pytest.raises(ModelArtifactError):
            load_operational_runtime_model(
                promoted_bundle,
                expected_bundle_sha256=model_bundle_sha256(
                    promoted_bundle
                ),
                allowed_origins=bad,
            )


def test_operational_model_rejects_bad_fingerprint(promoted_bundle):
    with pytest.raises(ModelArtifactError, match="fingerprint"):
        load_operational_runtime_model(
            promoted_bundle,
            expected_bundle_sha256="0" * 64,
            allowed_origins={SourceOrigin.SIMULATED},
        )
    with pytest.raises(ModelArtifactError, match="fingerprint"):
        load_operational_runtime_model(
            promoted_bundle,
            expected_bundle_sha256="",
            allowed_origins={SourceOrigin.SIMULATED},
        )


def test_operational_model_rejects_invalid_audit(promoted_bundle):
    _edit_metadata(
        promoted_bundle,
        "dataset_audit",
        {"training_input_valid": False, "source_origin_counts": {}},
    )
    with pytest.raises(ModelArtifactError, match="audit"):
        load_operational_runtime_model(
            promoted_bundle,
            expected_bundle_sha256=model_bundle_sha256(promoted_bundle),
            allowed_origins={SourceOrigin.SIMULATED},
        )


def test_research_loader_still_rejects_promoted(promoted_bundle):
    """The research path is untouched: promoted models are not research."""
    with pytest.raises(ModelArtifactError, match="research-only"):
        load_research_runtime_model(
            promoted_bundle,
            expected_bundle_sha256=model_bundle_sha256(promoted_bundle),
        )


def test_processor_rejects_narrow_allowlist(promoted_bundle):
    """Construction fails when the deployment allowlist is narrower
    than the champion's training origins."""
    with pytest.raises(ModelArtifactError, match="allowlist"):
        build_operational_processor(
            _ca_certificate(),
            context_resolver=lambda session, record: None,
            model_directory=promoted_bundle,
            expected_bundle_sha256=model_bundle_sha256(promoted_bundle),
            allowed_origins={SourceOrigin.SIMULATED},
        )


def test_processor_origin_gate_fail_closed(promoted_bundle):
    """Directly exercise the per-record origin gate."""
    fingerprint = model_bundle_sha256(promoted_bundle)
    # Load with full allowlist so construction succeeds.
    processor, _ = build_operational_processor(
        _ca_certificate(),
        context_resolver=lambda session, record: None,
        model_directory=promoted_bundle,
        expected_bundle_sha256=fingerprint,
        allowed_origins={
            SourceOrigin.SIMULATED,
            SourceOrigin.PHYSICAL_DEMO,
        },
    )
    # A record with an origin outside the allowlist fails before any
    # session/DB work (session=None proves it never touches the DB).
    record = SimpleNamespace(source_origin=SourceOrigin.EXTERNAL)
    with pytest.raises(ValueError, match="allowlist"):
        processor(None, record)
    record2 = SimpleNamespace(source_origin="NOT_AN_ORIGIN")
    with pytest.raises(ValueError, match="allowlist"):
        processor(None, record2)
