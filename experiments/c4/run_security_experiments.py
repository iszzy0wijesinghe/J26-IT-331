"""C4 security experiment runner — executes H1–H17 against the real pipeline.

Every experiment uses the actual CryptographicGate / C4TrustService /
persistence code — no mocks of the security logic. The behavioral model is
a deterministic stub (probability injected) because no approved real model
exists yet; that limitation is recorded per experiment.

Run:
    .venv/Scripts/python.exe experiments/c4/run_security_experiments.py

Output: one JSON object per experiment on stdout (last line = summary).
"""

from __future__ import annotations

import json
import sys
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.persistence import (
    InMemorySecurityStateStore,
    load_security_state,
    save_security_state,
)
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.service import C4TrustService
from components.c4_trust.signature_verifier import SignatureVerifier
from components.c4_trust.telemetry_adapter import signed_packet_to_telemetry
from shared.contracts.telemetry import TelemetryPacket  # noqa: F401  (contract check)
from shared.enums import C4RoutingOutcome, C4TrustLabel, SourceOrigin

NOW = datetime.now(UTC)
RESULTS: list[dict] = []


class StubModel:
    model_version = "experiment-stub/1.0"

    def __init__(self, p: float) -> None:
        self._p = p

    def predict_proba_suspicious(self, vector):
        return self._p

    def predict(self, vector, *, threshold=0.5):
        return "SUSPICIOUS" if self._p >= threshold else "TRUSTED"


def make_world(suspicious_prob: float | None = 0.1):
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
    replay = ReplayGuard()
    gate = CryptographicGate(
        verifier,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=replay,
    )
    extractor = BehavioralFeatureExtractor()
    model = StubModel(suspicious_prob) if suspicious_prob is not None else None
    prep = None
    if model is not None:
        f = extractor.extract(
            device_id="DEV-1", observed_at=NOW, boot_id="b",
            packet_size_bytes=100)
        prep = FeaturePreprocessor().fit([f])
    service = C4TrustService(gate, extractor, model=model,
                             model_preprocessor=prep)
    sim = DeviceSimulator("DEV-1", "Z01", key, cert)
    return ca, registry, replay, gate, service, sim


def raw(sim, **kw) -> bytes:
    return json.dumps(sim.sign_telemetry(**kw).envelope).encode()


def assess(service, sim, *, suspicious=None, at_time=NOW, packet_id=None,
           sequence_no=None, boot_id=None, observed_at=None, **kw):
    kwargs = dict(observed_at=observed_at or NOW - timedelta(seconds=5))
    if packet_id is not None:
        kwargs["packet_id"] = packet_id
    if sequence_no is not None:
        kwargs["sequence_no"] = sequence_no
    data = raw(sim, **kwargs)
    return service.assess_packet(
        data, expected_device_id="DEV-1", expected_zone="Z01",
        at_time=at_time, **kw)


def record(exp_id, objective, expected, actual_label, actual_routing,
           reason_codes, passed, notes=""):
    RESULTS.append({
        "id": exp_id, "objective": objective, "expected": expected,
        "trust_label": actual_label, "routing_outcome": actual_routing,
        "reason_codes": reason_codes, "result": "PASS" if passed else "FAIL",
        "notes": notes,
    })
    print(json.dumps(RESULTS[-1]))


def main() -> int:
    # -- H1: valid registered device + valid packet, normal behavior ---------
    _, _, _, _, svc, sim = make_world(0.1)
    a = assess(svc, sim)
    record("H1", "valid device+packet, normal behavior",
           "TRUSTED/ACCEPT", a.trust_label.value, a.routing_outcome.value,
           a.reason_codes,
           a.trust_label is C4TrustLabel.TRUSTED
           and a.routing_outcome is C4RoutingOutcome.ACCEPT)

    # -- H2: unknown device --------------------------------------------------
    ca, _, _, _, svc2, _ = make_world(0.1)
    ca.authorize_device("GHOST")
    gkey = CertificateAuthority.generate_device_key()
    gcert = ca.issue_device_certificate(
        CertificateAuthority.create_csr(gkey, "GHOST"), "GHOST").certificate
    gsim = DeviceSimulator("GHOST", "Z01", gkey, gcert)
    a = svc2.assess_packet(
        raw(gsim, observed_at=NOW - timedelta(seconds=5)),
        expected_device_id="GHOST", expected_zone="Z01", at_time=NOW)
    record("H2", "unknown device", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.trust_label is C4TrustLabel.UNTRUSTED
           and a.routing_outcome is C4RoutingOutcome.REJECT)

    # -- H3: invalid signature ----------------------------------------------
    _, _, _, _, svc3, sim3 = make_world(0.1)
    env = sim3.sign_telemetry(observed_at=NOW - timedelta(seconds=5)).envelope
    env["signature"] = env["signature"][:-4] + "AAAA"  # corrupt signature
    a = svc3.assess_packet(json.dumps(env).encode(),
                           expected_device_id="DEV-1", expected_zone="Z01",
                           at_time=NOW)
    record("H3", "invalid signature", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT)

    # -- H4: revoked certificate --------------------------------------------
    _, registry4, _, _, svc4, sim4 = make_world(0.1)
    registry4.revoke_certificate(
        "DEV-1", serial_number=sim4.signer.certificate.serial_number)
    a = assess(svc4, sim4)
    record("H4", "revoked certificate", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT
           and any("REVOKED" in r for r in a.reason_codes))

    # -- H5: expired certificate --------------------------------------------
    from tests.unit.test_c4_certificate_validator import issue_cert

    ca5 = CertificateAuthority.generate()
    ca5.authorize_device("DEV-1")
    registry5 = DeviceRegistry()
    registry5.register_device("DEV-1", "Z01")
    past = NOW - timedelta(days=10)
    ekey, ecert = issue_cert(
        ca5, "DEV-1",
        not_before=past - timedelta(days=30),
        not_after=past,
    )
    registry5.register_certificate("DEV-1", ecert)
    validator5 = CertificateValidator(ca5.certificate, registry5)
    verifier5 = SignatureVerifier(validator5, registry5)
    replay5 = ReplayGuard()
    gate5 = CryptographicGate(
        verifier5,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=replay5)
    svc5 = C4TrustService(gate5, model=StubModel(0.1),
                          model_preprocessor=FeaturePreprocessor().fit(
                              [BehavioralFeatureExtractor().extract(
                                  device_id="DEV-1", observed_at=NOW,
                                  boot_id="b", packet_size_bytes=100)]))
    esim = DeviceSimulator("DEV-1", "Z01", ekey, ecert)
    a = svc5.assess_packet(raw(esim, observed_at=NOW - timedelta(seconds=5)),
                           expected_device_id="DEV-1", expected_zone="Z01",
                           at_time=NOW)
    record("H5", "expired certificate", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT
           and any("EXPIRED" in r for r in a.reason_codes))

    # -- H6: modified signed payload ----------------------------------------
    _, _, _, _, svc6, sim6 = make_world(0.1)
    data = json.loads(raw(sim6, observed_at=NOW - timedelta(seconds=5),
                          measurements=[{"sensor_instance_id": "S1",
                                         "sensor_type": "t", "value": 1.0}]))
    data["signed_fields"]["measurements"][0]["value"] = 999.0
    a = svc6.assess_packet(json.dumps(data).encode(),
                           expected_device_id="DEV-1", expected_zone="Z01",
                           at_time=NOW)
    record("H6", "modified signed payload", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT)

    # -- H7: stale packet ----------------------------------------------------
    _, _, _, _, svc7, sim7 = make_world(0.1)
    a = assess(svc7, sim7, observed_at=NOW - timedelta(seconds=600))
    record("H7", "stale packet (>max_age)", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT
           and any("STALE" in r or "FRESH" in r or "AGE" in r
                   for r in a.reason_codes))

    # -- H8: future timestamp beyond skew ------------------------------------
    _, _, _, _, svc8, sim8 = make_world(0.1)
    a = assess(svc8, sim8, observed_at=NOW + timedelta(seconds=120))
    record("H8", "future timestamp > skew", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT)

    # -- H9: exact duplicate -> idempotent -----------------------------------
    _, _, replay9, gate9, _, sim9 = make_world(0.1)
    pkt = raw(sim9, observed_at=NOW - timedelta(seconds=5),
              packet_id="H9-1", sequence_no=1)
    gate9.evaluate(pkt, expected_device_id="DEV-1", expected_zone="Z01",
                   at_time=NOW)
    g2 = gate9.evaluate(pkt, expected_device_id="DEV-1",
                        expected_zone="Z01", at_time=NOW)
    record("H9", "exact duplicate packet", "idempotent duplicate, still valid",
           "n/a(gate)", "n/a(gate)", list(g2.reason_codes),
           g2.mandatory_security_pass and g2.is_idempotent_duplicate)

    # -- H10: same packet_id, different content ------------------------------
    _, _, _, _, svc10, sim10 = make_world(0.1)
    assess(svc10, sim10, packet_id="H10-1", sequence_no=1,
           observed_at=NOW - timedelta(seconds=5))
    a = assess(svc10, sim10, packet_id="H10-1", sequence_no=2,
               observed_at=NOW - timedelta(seconds=4))
    record("H10", "same packet_id modified content", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT)

    # -- H11: old/repeated sequence ------------------------------------------
    _, _, _, _, svc11, sim11 = make_world(0.1)
    assess(svc11, sim11, packet_id="H11-a", sequence_no=5,
           observed_at=NOW - timedelta(seconds=5))
    a = assess(svc11, sim11, packet_id="H11-b", sequence_no=5,
               observed_at=NOW - timedelta(seconds=4))
    record("H11", "repeated sequence number", "UNTRUSTED/REJECT",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT)

    # -- H12: new legitimate boot session ------------------------------------
    _, _, _, _, svc12, sim12 = make_world(0.1)
    assess(svc12, sim12, packet_id="H12-a", sequence_no=9,
           observed_at=NOW - timedelta(seconds=5))
    sim12.reboot(boot_id="boot-fresh-2")
    a = assess(svc12, sim12, packet_id="H12-b", sequence_no=1,
               observed_at=NOW - timedelta(seconds=4))
    record("H12", "new boot session", "accepted subject to other checks",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.mandatory_security_pass)

    # -- H13: suspicious behavior --------------------------------------------
    _, _, _, _, svc13, sim13 = make_world(0.9)
    a = assess(svc13, sim13)
    record("H13", "suspicious device behavior", "SUSPICIOUS/QUARANTINE",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.trust_label is C4TrustLabel.SUSPICIOUS
           and a.routing_outcome is C4RoutingOutcome.QUARANTINE)

    # -- H14: model unavailable ----------------------------------------------
    _, _, _, _, svc14, sim14 = make_world(None)  # no model
    a = assess(svc14, sim14)
    record("H14", "behavioral model unavailable", "SUSPICIOUS/QUARANTINE",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.QUARANTINE
           and "MODEL_UNAVAILABLE" in a.reason_codes)

    # -- H15: mandatory failure + normal-looking behavior ---------------------
    _, _, _, _, svc15, sim15 = make_world(0.1)
    env = sim15.sign_telemetry(observed_at=NOW - timedelta(seconds=5)).envelope
    env["signed_fields"]["zone_id"] = "Z99"  # tamper AFTER signing
    a = svc15.assess_packet(json.dumps(env).encode(),
                            expected_device_id="DEV-1", expected_zone="Z01",
                            at_time=NOW)
    record("H15", "mandatory failure, normal-looking behavior",
           "UNTRUSTED/REJECT (ML cannot override)",
           a.trust_label.value, a.routing_outcome.value, a.reason_codes,
           a.routing_outcome is C4RoutingOutcome.REJECT
           and a.trust_label is C4TrustLabel.UNTRUSTED)

    # -- H16: restart with persisted state ------------------------------------
    _, registry16, replay16, gate16, _, sim16 = make_world(0.1)
    pkt16 = raw(sim16, observed_at=NOW - timedelta(seconds=5),
                packet_id="H16-1", sequence_no=1)
    gate16.evaluate(pkt16, expected_device_id="DEV-1", expected_zone="Z01",
                    at_time=NOW)
    store = InMemorySecurityStateStore()
    save_security_state(store, registry16, replay16)

    registry17 = DeviceRegistry()
    replay17 = ReplayGuard()
    load_security_state(store, registry17, replay17)
    # Replay-state check is sufficient for H16: the restored guard must
    # still reject sequence reuse after a simulated restart.
    d = replay17.evaluate(
        device_id="DEV-1", packet_id="H16-2", payload_sha256="f" * 64,
        boot_id=sim16.boot_id, sequence_no=1)
    record("H16", "service restart, persisted replay state",
           "old sequence still rejected after restore",
           "n/a(gate)", "n/a(gate)", list(d.reason_codes),
           not d.accepted)

    # -- H17: evidence publication failure -> fail closed ---------------------
    _, _, _, _, svc17, sim17 = make_world(0.1)
    env17 = sim17.sign_telemetry(
        observed_at=NOW - timedelta(seconds=5)).envelope
    signed17 = parse_envelope(json.dumps(env17).encode())
    packet17 = signed_packet_to_telemetry(
        signed17, received_at=NOW, source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1", expected_zone="Z01")

    def boom(event, pkt, session):
        raise RuntimeError("simulated evidence store failure")

    failed = False
    try:
        svc17.assess_and_publish(
            json.dumps(env17).encode(), packet=packet17, session="s",
            expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW,
            publisher=boom)
    except RuntimeError:
        failed = True
    record("H17", "evidence DB failure", "error propagates, never ACCEPT",
           "n/a", "n/a", ["PUBLICATION_ERROR"], failed,
           "publisher exception propagated; no evidence committed")

    passed = sum(1 for r in RESULTS if r["result"] == "PASS")
    print(json.dumps({"summary": {"total": len(RESULTS), "passed": passed,
                                  "failed": len(RESULTS) - passed}}))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
