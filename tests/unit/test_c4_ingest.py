"""Unit tests for the C4 ingest pipeline (downstream ACCEPT routing).

Verifies: all security checks + ML run before routing; ONLY ACCEPT packets
reach the downstream sink; QUARANTINE/REJECT never do; evidence is staged
for every outcome; failures propagate (fail closed).
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.ingest import ingest_signed_packet
from components.c4_trust.packet_envelope import PacketFormatError, parse_envelope
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.service import C4TrustService
from components.c4_trust.signature_verifier import SignatureVerifier
from components.c4_trust.telemetry_adapter import TelemetryAdapterError
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import C4RoutingOutcome, C4TrustLabel, SourceOrigin

NOW = datetime.now(UTC) + timedelta(minutes=1)
RECEIVED = NOW


class StubModel:
    model_version = "stub/1.0"

    def __init__(self, p: float) -> None:
        self._p = p

    def predict_proba_suspicious(self, vector):
        return self._p

    def predict(self, vector, *, threshold=0.5):
        return "SUSPICIOUS" if self._p >= threshold else "TRUSTED"


class RecordingDownstream:
    def __init__(self) -> None:
        self.calls = []

    def accept(self, packet, assessment, session=None):
        self.calls.append((packet, assessment))


class FailingDownstream:
    def accept(self, packet, assessment, session=None):
        raise RuntimeError("downstream store failed")


def make_stack(suspicious_prob=0.1):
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
        verifier,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=ReplayGuard(),
    )
    extractor = BehavioralFeatureExtractor()
    model = StubModel(suspicious_prob) if suspicious_prob is not None else None
    prep = None
    if model is not None:
        f = extractor.extract(device_id="DEV-1", observed_at=NOW,
                              boot_id="b", packet_size_bytes=100)
        prep = FeaturePreprocessor().fit([f])
    service = C4TrustService(gate, extractor, model=model,
                             model_preprocessor=prep)
    sim = DeviceSimulator("DEV-1", "Z01", key, cert)
    return service, sim


def raw(sim, **kw) -> bytes:
    return json.dumps(sim.sign_telemetry(**kw).envelope).encode()


def ingest(service, sim, downstream=None, events=None, **kw):
    data = raw(sim, observed_at=NOW - timedelta(seconds=5), **kw)

    def publisher(event, packet, session):
        if events is not None:
            events.append(event)

    return ingest_signed_packet(
        service, data,
        session="fake-session",
        received_at=RECEIVED,
        source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
        downstream=downstream,
        publisher=publisher,
    )


# --------------------------------------------------------------- routing


def test_accept_reaches_downstream_with_packet_and_assessment() -> None:
    service, sim = make_stack(0.1)
    downstream = RecordingDownstream()
    events = []
    a = ingest(service, sim, downstream=downstream, events=events)
    assert a.routing_outcome is C4RoutingOutcome.ACCEPT
    assert a.trust_label is C4TrustLabel.TRUSTED
    assert len(downstream.calls) == 1
    packet, assessment = downstream.calls[0]
    assert isinstance(packet, TelemetryPacket)
    assert packet.packet_id == a.packet_id
    assert assessment is a
    assert len(events) == 1  # evidence staged for ACCEPT too


def test_quarantine_never_reaches_downstream() -> None:
    service, sim = make_stack(0.9)
    downstream = RecordingDownstream()
    events = []
    a = ingest(service, sim, downstream=downstream, events=events)
    assert a.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert downstream.calls == []
    assert len(events) == 1  # quarantine evidence still recorded
    assert events[0].payload["routing_outcome"] == "QUARANTINE"


def test_model_unavailable_quarantines_without_downstream() -> None:
    service, sim = make_stack(None)  # no model -> MODEL_UNAVAILABLE
    downstream = RecordingDownstream()
    a = ingest(service, sim, downstream=downstream)
    assert a.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert "MODEL_UNAVAILABLE" in a.reason_codes
    assert downstream.calls == []


def test_reject_never_reaches_downstream() -> None:
    service, sim = make_stack(0.1)
    downstream = RecordingDownstream()
    events = []
    data = json.loads(raw(sim, observed_at=NOW - timedelta(seconds=5)))
    # Tamper a non-identity signed field so the adapter passes and the
    # cryptographic gate itself must catch the signature mismatch.
    data["signed_fields"]["measurements"] = [
        {"sensor_instance_id": "s1", "sensor_type": "soil_moisture",
         "value": 99.9, "unit": "pct"}
    ]

    def publisher(event, packet, session):
        events.append(event)

    a = ingest_signed_packet(
        service, json.dumps(data).encode(),
        session="s", received_at=RECEIVED,
        source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1", expected_zone="Z01",
        at_time=NOW, downstream=downstream, publisher=publisher,
    )
    assert a.routing_outcome is C4RoutingOutcome.REJECT

    assert a.trust_label is C4TrustLabel.UNTRUSTED
    assert downstream.calls == []
    assert len(events) == 1  # rejection evidence retained


def test_idempotent_duplicate_not_redelivered_downstream() -> None:
    """A retransmitted identical packet is re-confirmed ACCEPT (retry
    safety) but must not reach C1/C3 a second time."""
    service, sim = make_stack(0.1)
    downstream = RecordingDownstream()
    data = raw(sim, observed_at=NOW - timedelta(seconds=5))
    ingest_signed_packet(
        service, data, session="s", received_at=RECEIVED,
        source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
        downstream=downstream, publisher=lambda e, p, s: None,
    )
    assert len(downstream.calls) == 1
    a2 = ingest_signed_packet(
        service, data, session="s", received_at=RECEIVED,
        source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
        downstream=downstream, publisher=lambda e, p, s: None,
    )
    assert a2.routing_outcome is C4RoutingOutcome.ACCEPT
    assert "DUPLICATE_RETRANSMISSION" in a2.reason_codes
    assert len(downstream.calls) == 1  # not delivered twice


def test_no_downstream_still_assesses_and_publishes() -> None:
    service, sim = make_stack(0.1)
    events = []
    a = ingest(service, sim, downstream=None, events=events)
    assert a.routing_outcome is C4RoutingOutcome.ACCEPT
    assert len(events) == 1


# ------------------------------------------------------------- fail closed


def test_downstream_failure_propagates() -> None:
    service, sim = make_stack(0.1)
    with pytest.raises(RuntimeError, match="downstream store failed"):
        ingest(service, sim, downstream=FailingDownstream())


def test_malformed_envelope_raises_before_anything() -> None:
    service, sim = make_stack(0.1)
    downstream = RecordingDownstream()
    events = []
    with pytest.raises(PacketFormatError):
        ingest_signed_packet(
            service, b"{not json",
            session="s", received_at=RECEIVED,
            source_origin=SourceOrigin.SIMULATED,
            expected_device_id="DEV-1", expected_zone="Z01",
            at_time=NOW, downstream=downstream,
            publisher=lambda e, p, s: events.append(e),
        )
    assert downstream.calls == []
    assert events == []


def test_server_side_identity_mismatch_rejected_by_adapter() -> None:
    """expected_zone comes from server config, not the packet: a wrong
    server-side expectation must fail before assessment."""
    service, sim = make_stack(0.1)
    with pytest.raises(TelemetryAdapterError, match="zone_id mismatch"):
        ingest_signed_packet(
            service, raw(sim, observed_at=NOW - timedelta(seconds=5)),
            session="s", received_at=RECEIVED,
            source_origin=SourceOrigin.SIMULATED,
            expected_device_id="DEV-1", expected_zone="Z99",
            at_time=NOW,
        )


def test_parse_envelope_used_transparently() -> None:
    """dict input is accepted (already-decoded envelope)."""
    service, sim = make_stack(0.1)
    env = sim.sign_telemetry(observed_at=NOW - timedelta(seconds=5)).envelope
    a = ingest_signed_packet(
        service, env,
        session="s", received_at=RECEIVED,
        source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1", expected_zone="Z01",
        at_time=NOW, publisher=lambda e, p, s: None,
    )
    assert a.mandatory_security_pass
    # sanity: parse path identical to direct use
    assert parse_envelope(env).packet_id == a.packet_id
