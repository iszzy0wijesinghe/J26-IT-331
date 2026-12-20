"""Unit tests for the C4 decision engine service (Part 7).

Covers the four-way decision policy, fail-closed degraded behavior,
evidence publication contract, and that ML can never override a
mandatory security failure.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.service import C4TrustService, ServiceConfig
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import (
    C4RoutingOutcome,
    C4TrustLabel,
    ProcessingStatus,
    SourceOrigin,
)

NOW = datetime.now(UTC) + timedelta(minutes=1)

class StubModel:
    """Deterministic stand-in for a behavioral model."""

    model_version = "stub/1.0"

    def __init__(self, suspicious_prob: float) -> None:
        self._p = suspicious_prob
        self.calls = 0

    def predict_proba_suspicious(self, vector: list[float]) -> float:
        self.calls += 1
        return self._p

    def predict(self, vector: list[float], *, threshold: float = 0.5) -> str:
        return "SUSPICIOUS" if self._p >= threshold else "TRUSTED"


def make_service(suspicious_prob=None, **freshness_kwargs):
    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-1")
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, "DEV-1")
    cert = ca.issue_device_certificate(csr, "DEV-1").certificate
    registry = DeviceRegistry()
    registry.register_device("DEV-1", "Z01")
    registry.register_certificate("DEV-1", cert)
    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    gate = CryptographicGate(
        verifier, freshness_checker=FreshnessChecker(FreshnessPolicy(**freshness_kwargs))
    )
    sim = DeviceSimulator("DEV-1", "Z01", key, cert)

    extractor = BehavioralFeatureExtractor()
    model = None
    prep = None
    if suspicious_prob is not None:
        model = StubModel(suspicious_prob)
        # Fit the preprocessor on one real feature vector.
        f = extractor.extract(
            device_id="DEV-1", observed_at=NOW, boot_id="b",
            packet_size_bytes=100,
        )
        prep = FeaturePreprocessor().fit([f])
    service = C4TrustService(gate, extractor, model=model, model_preprocessor=prep)
    return service, sim, gate


def raw(sim, **kwargs) -> bytes:
    return json.dumps(sim.sign_telemetry(**kwargs).envelope).encode()


def make_packet(env: dict) -> TelemetryPacket:
    sf = env["signed_fields"]
    return TelemetryPacket(
        schema_version="1.0",
        packet_id=sf["packet_id"],
        device_id=sf["device_id"],
        zone_id=sf["zone_id"],
        boot_id=sf["boot_id"],
        sequence_no=sf["sequence_no"],
        observed_at=NOW,
        received_at=NOW,
        source_origin=SourceOrigin.SIMULATED,
        correlation_id="corr-1",
    )


# ------------------------------------------------------------- decision policy


def test_mandatory_pass_normal_behavior_trusted() -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    a = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
    )
    assert a.mandatory_security_pass
    assert a.trust_label is C4TrustLabel.TRUSTED
    assert a.routing_outcome is C4RoutingOutcome.ACCEPT
    assert a.behavioural_score == pytest.approx(0.1)
    assert a.trust_score == pytest.approx(0.1)
    assert a.model_version == "stub/1.0"
    assert a.processing_status is ProcessingStatus.OK
    assert a.security_policy_version
    assert a.assessment_id.startswith("c4a-")
    assert a.correlation_id is None


def test_mandatory_pass_suspicious_behavior_quarantined() -> None:
    service, sim, _ = make_service(suspicious_prob=0.9)
    a = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
    )
    assert a.mandatory_security_pass
    assert a.trust_label is C4TrustLabel.SUSPICIOUS
    assert a.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert a.behavioural_score == pytest.approx(0.9)


def test_mandatory_pass_model_unavailable_degraded() -> None:
    service, sim, _ = make_service()  # no model
    a = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
    )
    assert a.mandatory_security_pass
    assert a.trust_label is C4TrustLabel.SUSPICIOUS
    assert a.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert a.processing_status is ProcessingStatus.MODEL_UNAVAILABLE
    assert "MODEL_UNAVAILABLE" in a.reason_codes
    assert a.behavioural_score is None
    assert a.trust_score is None


def test_mandatory_failure_rejects_even_with_normal_ml() -> None:
    service, sim, _ = make_service(suspicious_prob=0.0)
    # Tampered payload -> mandatory FAIL; model must not override.
    env = sim.sign_telemetry(observed_at=NOW).envelope
    env["signed_fields"]["sequence_no"] += 5
    a = service.assess_packet(
        json.dumps(env).encode(),
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
    )
    assert not a.mandatory_security_pass
    assert a.trust_label is C4TrustLabel.UNTRUSTED
    assert a.routing_outcome is C4RoutingOutcome.REJECT
    assert a.behavioural_score is None
    assert a.model_version is None


def test_unknown_device_rejected() -> None:
    service, sim, _ = make_service(suspicious_prob=0.0)
    a = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-UNKNOWN", expected_zone="Z01", at_time=NOW,
    )
    assert a.trust_label is C4TrustLabel.UNTRUSTED
    assert a.routing_outcome is C4RoutingOutcome.REJECT
    assert any("DEVICE" in r or "UNKNOWN" in r for r in a.reason_codes)


def test_behavioral_exception_fails_closed() -> None:
    service, sim, _ = make_service(suspicious_prob=0.0)
    # Corrupt the preprocessor so transform raises -> degraded quarantine.
    service._preprocessor = object()
    a = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
    )
    assert a.trust_label is C4TrustLabel.SUSPICIOUS
    assert a.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert a.processing_status is ProcessingStatus.MODEL_UNAVAILABLE


def test_threshold_boundary() -> None:
    service, sim, _ = make_service(suspicious_prob=0.5)
    service.config = ServiceConfig(suspicious_threshold=0.5)
    a = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
    )
    assert a.trust_label is C4TrustLabel.SUSPICIOUS  # >= threshold


def test_malformed_packet_assessment() -> None:
    service, _, _ = make_service()
    a = service.assess_packet(
        b"not json", expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW
    )
    assert a.trust_label is C4TrustLabel.UNTRUSTED
    assert a.routing_outcome is C4RoutingOutcome.REJECT
    assert a.packet_id == "unknown"


def test_naive_at_time_normalized() -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    a = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-1", expected_zone="Z01",
at_time=NOW.replace(tzinfo=None),    )
    assert a.mandatory_security_pass
    assert a.generated_at.tzinfo is not None


# ------------------------------------------------------------- evidence path


def test_assess_and_publish_stages_evidence() -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    env = sim.sign_telemetry(observed_at=NOW - timedelta(seconds=5)).envelope
    packet = make_packet(env)  # TelemetryPacket mirror of the envelope
    calls = []

    def publisher(event, pkt, session):
        calls.append((event, pkt, session))

    a = service.assess_and_publish(
        json.dumps(env).encode(),
        packet=packet,
        session="fake-session",
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
        publisher=publisher,
    )
    assert a.trust_label is C4TrustLabel.TRUSTED
    assert len(calls) == 1
    event, pkt, session = calls[0]
    assert pkt is packet
    assert session == "fake-session"
    # Enriched component-owned evidence payload.
    assert event.component == "C4"
    assert event.event_type == "ASSESSMENT"
    assert event.packet_id == packet.packet_id
    assert event.payload["mandatory_security_pass"] is True
    assert event.payload["routing_outcome"] == "ACCEPT"
    assert event.payload["certificate_fingerprint"]
    assert event.payload["certificate_serial"] is not None
    assert event.payload["payload_sha256"]
    assert event.payload["security_event_category"] == "ACCEPTED"
    names = {c["name"] for c in event.payload["security_checks"]}
    assert names == {"IDENTITY", "AUTHENTICATION", "INTEGRITY",
                     "FRESHNESS", "REPLAY"}
    assert all(c["status"] == "PASS" for c in event.payload["security_checks"])


def test_assess_and_publish_propagates_failure() -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    env = sim.sign_telemetry(observed_at=NOW - timedelta(seconds=5)).envelope
    packet = make_packet(env)

    def failing_publisher(event, pkt, session):
        raise RuntimeError("db down")

    with pytest.raises(RuntimeError):
        service.assess_and_publish(
            json.dumps(env).encode(),
            packet=packet,
            session="s",
            expected_device_id="DEV-1",
            expected_zone="Z01",
            at_time=NOW,
            publisher=failing_publisher,
        )


def test_rejected_packet_still_publishes_evidence() -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    env = sim.sign_telemetry(observed_at=NOW - timedelta(seconds=5)).envelope
    packet = make_packet(env)
    calls = []
    env["signed_fields"]["zone_id"] = "Z99"  # tamper -> mandatory FAIL
    a = service.assess_and_publish(
        json.dumps(env).encode(),
        packet=packet,
        session="s",
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
        publisher=lambda e_, p_, s_: calls.append(e_),
    )
    assert a.routing_outcome is C4RoutingOutcome.REJECT
    assert len(calls) == 1  # rejection evidence retained for audit
    assert calls[0].payload["security_event_category"] == (
        "MANDATORY_SECURITY_FAILURE"
    )
    assert calls[0].payload["mandatory_security_pass"] is False


def test_duplicate_retransmission_assessed_idempotently() -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    pkt = raw(sim, observed_at=NOW - timedelta(seconds=5),
              packet_id="DUP-1", sequence_no=7)
    a1 = service.assess_packet(pkt, expected_device_id="DEV-1",
                               expected_zone="Z01", at_time=NOW)
    a2 = service.assess_packet(pkt, expected_device_id="DEV-1",
                               expected_zone="Z01", at_time=NOW)
    assert a1.mandatory_security_pass and a2.mandatory_security_pass
    assert a2.trust_label is C4TrustLabel.TRUSTED


def test_quarantine_publishes_evidence() -> None:
    service, sim, _ = make_service(suspicious_prob=0.9)
    env = sim.sign_telemetry(observed_at=NOW - timedelta(seconds=5)).envelope
    packet = make_packet(env)
    calls = []
    a = service.assess_and_publish(
        json.dumps(env).encode(),
        packet=packet,
        session="s",
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
        publisher=lambda e_, p_, s_: calls.append(e_),
    )
    assert a.trust_label is C4TrustLabel.SUSPICIOUS
    assert a.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert len(calls) == 1
    assert calls[0].payload["security_event_category"] == (
        "BEHAVIORAL_QUARANTINE"
    )
    assert calls[0].payload["routing_outcome"] == "QUARANTINE"


def test_assess_and_publish_with_adapter_produced_packet() -> None:
    """End-to-end: signed envelope -> parse -> telemetry adapter -> publish."""
    from components.c4_trust.packet_envelope import parse_envelope
    from components.c4_trust.telemetry_adapter import signed_packet_to_telemetry

    service, sim, _ = make_service(suspicious_prob=0.1)
    env = sim.sign_telemetry(
        observed_at=NOW - timedelta(seconds=5),
        measurements=[{"sensor_instance_id": "m-1",
                       "sensor_type": "RAINGAUGE", "value": 3.2}],
    ).envelope
    signed = parse_envelope(json.dumps(env).encode())
    packet = signed_packet_to_telemetry(
        signed,
        received_at=NOW,
        source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        correlation_id="corr-adapter",
    )
    calls = []
    a = service.assess_and_publish(
        json.dumps(env).encode(),
        packet=packet,
        session="s",
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
        publisher=lambda e_, p_, s_: calls.append(e_),
    )
    assert a.trust_label is C4TrustLabel.TRUSTED
    assert a.routing_outcome is C4RoutingOutcome.ACCEPT
    assert len(calls) == 1
    assert calls[0].packet_id == packet.packet_id
    assert calls[0].payload["data_provenance"] == "SIMULATED"


def test_duplicate_reuses_behavioral_result(monkeypatch) -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    packet = raw(sim, observed_at=NOW - timedelta(seconds=5))

    first = service.assess_packet(
        packet,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )

    def unexpected_inference(*args, **kwargs):
        raise AssertionError("Duplicate reran behavioral inference")

    monkeypatch.setattr(service, "_evaluate_behavioral", unexpected_inference)

    duplicate = service.assess_packet(
        packet,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )

    assert first.routing_outcome.value == "ACCEPT"
    assert duplicate.routing_outcome == first.routing_outcome
    assert duplicate.behavioural_score == first.behavioural_score
    assert "DUPLICATE_RETRANSMISSION" in duplicate.reason_codes


def test_duplicate_preserves_quarantine_decision(monkeypatch) -> None:
    service, sim, _ = make_service(suspicious_prob=0.9)
    packet = raw(sim, observed_at=NOW - timedelta(seconds=5))

    first = service.assess_packet(
        packet,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )

    def unexpected_inference(*args, **kwargs):
        raise AssertionError("Duplicate reran behavioral inference")

    monkeypatch.setattr(service, "_evaluate_behavioral", unexpected_inference)

    duplicate = service.assess_packet(
        packet,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )

    assert first.routing_outcome.value == "QUARANTINE"
    assert duplicate.routing_outcome == first.routing_outcome
    assert duplicate.behavioural_score == first.behavioural_score


def test_duplicate_without_cached_decision_quarantined(monkeypatch) -> None:
    service, sim, _ = make_service(suspicious_prob=0.1)
    packet = raw(sim, observed_at=NOW - timedelta(seconds=5))

    service.assess_packet(
        packet,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )

    service._behavioral_cache.clear()

    def unexpected_inference(*args, **kwargs):
        raise AssertionError("Unknown duplicate reran behavioral inference")

    monkeypatch.setattr(service, "_evaluate_behavioral", unexpected_inference)

    duplicate = service.assess_packet(
        packet,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )

    assert duplicate.mandatory_security_pass
    assert duplicate.routing_outcome.value == "QUARANTINE"
    assert "DUPLICATE_DECISION_UNAVAILABLE" in duplicate.reason_codes


class RecordingDecisionStore:
    def __init__(self):
        self.decisions = {}
        self.reads = 0
        self.writes = 0
        self.fail_on_save = False

    def load(self, device_id, packet_id, payload_sha256):
        self.reads += 1
        return self.decisions.get(
            (device_id, packet_id, payload_sha256)
        )

    def save(self, device_id, packet_id, payload_sha256, decision):
        if self.fail_on_save:
            raise RuntimeError("Decision storage failure")

        self.writes += 1
        self.decisions[
            (device_id, packet_id, payload_sha256)
        ] = decision


def assess_persistent(service, packet):
    return service.assess_packet(
        packet,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )


def test_persistent_duplicate_preserves_original_decision():
    service, sim, gate = make_service(suspicious_prob=0.1)
    store = RecordingDecisionStore()

    first_service = C4TrustService(
        gate,
        service._features,
        model=service._model,
        model_preprocessor=service._preprocessor,
        decision_store=store,
    )

    packet = raw(
        sim,
        observed_at=NOW - timedelta(seconds=5),
    )

    first = assess_persistent(first_service, packet)

    restarted_service = C4TrustService(
        gate,
        config=ServiceConfig(suspicious_threshold=0.05),
        decision_store=store,
    )

    second = assess_persistent(restarted_service, packet)

    assert first.routing_outcome is C4RoutingOutcome.ACCEPT
    assert second.routing_outcome is C4RoutingOutcome.ACCEPT
    assert second.behavioural_score == first.behavioural_score
    assert second.model_version == first.model_version
    assert "DUPLICATE_RETRANSMISSION" in second.reason_codes
    assert store.writes == 1
    assert service._model.calls == 1


def test_persistent_duplicate_without_decision_quarantined():
    service, sim, gate = make_service(suspicious_prob=0.1)

    packet = raw(
        sim,
        observed_at=NOW - timedelta(seconds=5),
    )

    assess_persistent(service, packet)

    store = RecordingDecisionStore()

    restarted_service = C4TrustService(
        gate,
        decision_store=store,
    )

    result = assess_persistent(restarted_service, packet)

    assert result.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert "DUPLICATE_DECISION_UNAVAILABLE" in result.reason_codes
    assert store.writes == 0


def test_persistent_decision_storage_failure_propagates():
    service, sim, gate = make_service(suspicious_prob=0.1)

    store = RecordingDecisionStore()
    store.fail_on_save = True

    persistent = C4TrustService(
        gate,
        service._features,
        model=service._model,
        model_preprocessor=service._preprocessor,
        decision_store=store,
    )

    with pytest.raises(RuntimeError, match="Decision storage failure"):
        assess_persistent(
            persistent,
            raw(sim, observed_at=NOW - timedelta(seconds=5)),
        )


def test_mandatory_failure_never_reads_persistent_decision():
    _, sim, gate = make_service(suspicious_prob=0.1)
    store = RecordingDecisionStore()

    service = C4TrustService(
        gate,
        decision_store=store,
    )

    assessment = service.assess_packet(
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="DEV-1",
        expected_zone="Z99",
        at_time=NOW,
    )

    assert assessment.routing_outcome is C4RoutingOutcome.REJECT
    assert store.reads == 0
    assert store.writes == 0


@pytest.mark.parametrize(
    "probability",
    [float("nan"), float("inf"), -0.1, 1.1],
)
def test_invalid_ml_probability_quarantined(probability):
    service, sim, _ = make_service(suspicious_prob=probability)

    assessment = assess_persistent(
        service,
        raw(sim, observed_at=NOW - timedelta(seconds=5)),
    )

    assert assessment.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert assessment.behavioural_score is None
    assert "MODEL_UNAVAILABLE" in assessment.reason_codes


def test_persistent_feature_storage_failure_propagates():
    service, sim, gate = make_service(suspicious_prob=0.1)

    class BrokenExtractor:
        def extract(self, **kwargs):
            raise RuntimeError("Feature storage failure")

    store = RecordingDecisionStore()

    persistent = C4TrustService(
        gate,
        BrokenExtractor(),
        model=service._model,
        model_preprocessor=service._preprocessor,
        decision_store=store,
    )

    with pytest.raises(RuntimeError, match="Feature storage failure"):
        assess_persistent(
            persistent,
            raw(sim, observed_at=NOW - timedelta(seconds=5)),
        )

    assert store.writes == 0
