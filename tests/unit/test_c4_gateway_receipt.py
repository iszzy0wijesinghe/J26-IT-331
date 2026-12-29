"""GNXRCPT1 gateway receipt protocol — backend unit + worker tests.

Covers encode/parse/sign/verify, trust failures, worker issuance at the
durable-decision boundary, and receipt-store semantics. Firmware
interoperability lives in test_c4_receipt_interop.py.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.gateway_receipt import (
    DISPOSITION_ACCEPT,
    DISPOSITION_QUARANTINE,
    DISPOSITION_REJECT,
    MAX_RECEIPT_BYTES,
    RECEIPT_SIGNATURE_BYTES,
    GatewayReceiptIssuer,
    InMemoryReceiptStore,
    IssuedReceipt,
    ReceiptError,
    ReceiptFormatError,
    ReceiptTrustStore,
    ReceiptVerificationError,
    disposition_for_routing,
    encode_receipt_fields,
    parse_receipt,
    public_key_fingerprint,
    public_key_raw_uncompressed,
    verify_receipt,
)
from components.c4_trust.inbox import InboxRecord, InboxStatus, InMemoryInboxStore
from components.c4_trust.inbox_worker import InboxWorker
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.service import C4TrustService
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import C4RoutingOutcome, SourceOrigin

NOW = datetime.now(UTC) + timedelta(minutes=1)
DEVICE = "DEV-RCPT"
ZONE = "Z01"
PACKET_HASH = hashlib.sha256(b"transmitted-envelope-bytes").digest()


def _issue(issuer=None, **overrides):
    issuer = issuer or GatewayReceiptIssuer.generate("c4-backend")
    kwargs = dict(
        device_id=DEVICE,
        packet_id="c4-boot-0000000000000001",
        receipt_id="c4stage-abc",
        wire_sha256=PACKET_HASH,
        disposition="ACCEPT",
        issued_at_ms=1_700_000_000_000,
    )
    kwargs.update(overrides)
    return issuer, issuer.issue(**kwargs)


def _trusted(issuer):
    return {issuer.key_id: issuer.public_key}


# ------------------------------------------------------------- encode/parse


def test_encode_parse_roundtrip() -> None:
    issuer, receipt = _issue()
    parsed = parse_receipt(receipt)
    assert parsed.receipt_version == "gnxrcpt/1"
    assert parsed.receipt_type == "telemetry_disposition"
    assert parsed.issuer_id == "c4-backend"
    assert parsed.key_id == issuer.key_id
    assert parsed.device_id == DEVICE
    assert parsed.packet_id == "c4-boot-0000000000000001"
    assert parsed.receipt_id == "c4stage-abc"
    assert parsed.wire_sha256 == PACKET_HASH
    assert parsed.disposition == "ACCEPT"
    assert parsed.disposition_code == DISPOSITION_ACCEPT
    assert parsed.issued_at_ms == 1_700_000_000_000
    assert len(parsed.signature_raw) == RECEIPT_SIGNATURE_BYTES
    assert len(receipt) <= MAX_RECEIPT_BYTES


@pytest.mark.parametrize(
    "disposition,code",
    [("ACCEPT", DISPOSITION_ACCEPT),
     ("QUARANTINE", DISPOSITION_QUARANTINE),
     ("REJECT", DISPOSITION_REJECT)],
)
def test_all_dispositions_verify(disposition, code) -> None:
    issuer, receipt = _issue(disposition=disposition)
    fields = verify_receipt(receipt, _trusted(issuer))
    assert fields.disposition == disposition
    assert fields.disposition_code == code


def test_key_id_defaults_to_public_key_fingerprint() -> None:
    issuer = GatewayReceiptIssuer.generate()
    assert issuer.key_id == public_key_fingerprint(issuer.public_key)
    assert issuer.key_id.startswith("sha256:")


def test_public_key_raw_is_uncompressed_p256_point() -> None:
    issuer = GatewayReceiptIssuer.generate()
    raw = public_key_raw_uncompressed(issuer.public_key)
    assert len(raw) == 65 and raw[0] == 4
    # Round-trip: the raw point must reconstruct the same public key.
    from cryptography.hazmat.primitives.asymmetric import ec as _ec
    x = int.from_bytes(raw[1:33], "big")
    y = int.from_bytes(raw[33:65], "big")
    assert _ec.EllipticCurvePublicNumbers(x, y, _ec.SECP256R1()).public_key() == \
        issuer.public_key


def test_from_private_key_pem_roundtrip() -> None:
    issuer = GatewayReceiptIssuer.generate("c4-gw")
    pem = issuer._private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    restored = GatewayReceiptIssuer.from_private_key_pem("c4-gw", pem)
    _, receipt = _issue(restored)
    verify_receipt(receipt, {restored.key_id: restored.public_key})


# ------------------------------------------------------- verification fails


def test_tampered_signed_field_rejected() -> None:
    issuer, receipt = _issue()
    receipt = bytearray(receipt)
    # Flip a byte inside issued_at_ms (still parses; signature must fail).
    receipt[-RECEIPT_SIGNATURE_BYTES - 8] ^= 0x01
    with pytest.raises(ReceiptVerificationError):
        verify_receipt(bytes(receipt), _trusted(issuer))


def test_tampered_disposition_rejected() -> None:
    issuer, receipt = _issue(disposition="ACCEPT")
    receipt = bytearray(receipt)
    # disposition is the byte right before the 8-byte issued_at_ms.
    receipt[-RECEIPT_SIGNATURE_BYTES - 8 - 1] ^= 0x01
    with pytest.raises((ReceiptFormatError, ReceiptVerificationError)):
        verify_receipt(bytes(receipt), _trusted(issuer))


def test_wrong_signing_key_rejected() -> None:
    issuer, receipt = _issue()
    other = GatewayReceiptIssuer.generate()
    # Same key_id claim but a different trusted key -> bad signature.
    with pytest.raises(ReceiptVerificationError):
        verify_receipt(receipt, {issuer.key_id: other.public_key})


def test_unknown_key_id_rejected() -> None:
    issuer, receipt = _issue()
    other = GatewayReceiptIssuer.generate()
    with pytest.raises(ReceiptVerificationError) as exc:
        verify_receipt(receipt, _trusted(other))
    assert exc.value.reason == "unknown_key_id"


def test_unknown_issuer_rejected() -> None:
    issuer, receipt = _issue()
    with pytest.raises(ReceiptVerificationError) as exc:
        verify_receipt(
            receipt, _trusted(issuer), expected_issuer_id="c4-other"
        )
    assert exc.value.reason == "unknown_issuer"


def test_wrong_device_receipt_rejected_by_verifier_context() -> None:
    # The Python verifier returns fields; binding to THIS device is the
    # firmware authenticator's job. Here we assert the fields expose the
    # claim so the C side can compare — a receipt for another device
    # parses but carries the foreign device_id.
    issuer, receipt = _issue(device_id="DEV-OTHER")
    fields = verify_receipt(receipt, _trusted(issuer))
    assert fields.device_id == "DEV-OTHER"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b"",                                     # empty
        lambda b: b[:10],                                  # truncated magic region
        lambda b: b[:-1],                                  # truncated signature
        lambda b: b + b"X",                                # trailing byte
        lambda b: b"BADMAGIC" + b[8:],                     # wrong magic
        # disposition byte -> 0 (invalid) / 4 (non-terminal)
        lambda b: b[:-73] + b"\x00" + b[-72:],
        lambda b: b[:-73] + b"\x04" + b[-72:],
    ],
)
def test_malformed_receipts_fail_safely(mutate) -> None:
    issuer, receipt = _issue()
    data = mutate(receipt)
    with pytest.raises((ReceiptFormatError, ReceiptVerificationError)):
        verify_receipt(data, _trusted(issuer))


def test_receipt_signed_by_device_key_still_verifies_but_is_wrong_trust() -> None:
    # A receipt signed by an arbitrary EC key verifies only if that key
    # is in the trusted set — proving trust is key-id scoped, not algo.
    device_key = ec.generate_private_key(ec.SECP256R1())
    issuer = GatewayReceiptIssuer("c4-backend", device_key)
    _, receipt = _issue(issuer)
    verify_receipt(receipt, {issuer.key_id: device_key.public_key()})
    # But it is NOT trusted under the real gateway key id.
    real = GatewayReceiptIssuer.generate()
    with pytest.raises(ReceiptVerificationError):
        verify_receipt(receipt, _trusted(real))


def test_encode_rejects_bad_inputs() -> None:
    base = dict(
        issuer_id="i", key_id="k", device_id="d", packet_id="p",
        receipt_id="r", wire_sha256=PACKET_HASH, disposition="ACCEPT",
        issued_at_ms=0,
    )
    with pytest.raises(ReceiptFormatError):
        encode_receipt_fields(**{**base, "disposition": "MAYBE"})
    with pytest.raises(ReceiptFormatError):
        encode_receipt_fields(**{**base, "wire_sha256": b"short"})
    with pytest.raises(ReceiptFormatError):
        encode_receipt_fields(**{**base, "device_id": "x" * 300})
    with pytest.raises(ReceiptFormatError):
        encode_receipt_fields(**{**base, "device_id": "has space"})
    with pytest.raises(ReceiptFormatError):
        encode_receipt_fields(**{**base, "issued_at_ms": True})


def test_receipt_id_preserves_staging_id() -> None:
    issuer = GatewayReceiptIssuer.generate()
    _, receipt = _issue(issuer, receipt_id="c4stage-" + "0" * 32)
    assert parse_receipt(receipt).receipt_id == "c4stage-" + "0" * 32


def test_disposition_for_routing() -> None:
    assert disposition_for_routing(C4RoutingOutcome.ACCEPT) == "ACCEPT"
    assert disposition_for_routing(C4RoutingOutcome.QUARANTINE) == "QUARANTINE"
    assert disposition_for_routing(C4RoutingOutcome.REJECT) == "REJECT"
    with pytest.raises(ReceiptFormatError):
        disposition_for_routing("FAILED")


# -------------------------------------------------------- trust key lifecycle


def test_trust_store_verify_and_rotation() -> None:
    store = ReceiptTrustStore()
    old = GatewayReceiptIssuer.generate("c4-backend", key_id="key-1")
    new = GatewayReceiptIssuer.generate("c4-backend", key_id="key-2")
    store.add_issuer(old)
    store.add_issuer(new)  # rotation overlap: both trusted
    for active in (old, new):
        _, receipt = _issue(active)
        fields = store.verify(receipt, expected_issuer_id="c4-backend")
        assert fields.key_id == active.key_id


def test_trust_store_rejects_revoked_and_expired() -> None:
    store = ReceiptTrustStore()
    issuer = GatewayReceiptIssuer.generate()
    store.add_issuer(
        issuer, not_before_ms=1_000, not_after_ms=2_000
    )
    _, receipt = _issue(issuer)
    # Outside validity window -> rejected.
    with pytest.raises(ReceiptVerificationError) as exc:
        store.verify(receipt, at_time_ms=500)
    assert exc.value.reason == "key_not_yet_valid"
    with pytest.raises(ReceiptVerificationError) as exc:
        store.verify(receipt, at_time_ms=2_000)
    assert exc.value.reason == "key_expired"
    # Inside window -> accepted.
    fields = store.verify(receipt, at_time_ms=1_500)
    assert fields.device_id == DEVICE
    # Revocation wins over validity.
    store.revoke(issuer.key_id)
    with pytest.raises(ReceiptVerificationError) as exc:
        store.verify(receipt, at_time_ms=1_500)
    assert exc.value.reason == "revoked_key"
    # Removal retires the key entirely.
    store.remove(issuer.key_id)
    with pytest.raises(ReceiptVerificationError) as exc:
        store.verify(receipt, at_time_ms=1_500)
    assert exc.value.reason == "unknown_key_id"


def test_trust_store_issuer_pinning() -> None:
    store = ReceiptTrustStore()
    issuer = GatewayReceiptIssuer.generate("c4-backend")
    # Pin the key to a different issuer: same key_id cannot be reused
    # under a foreign issuer claim.
    store.add_key(issuer.key_id, issuer.public_key, issuer_id="c4-other")
    _, receipt = _issue(issuer)
    with pytest.raises(ReceiptVerificationError) as exc:
        store.verify(receipt)
    assert exc.value.reason == "issuer_key_mismatch"


def test_trust_store_rejects_bad_config() -> None:
    store = ReceiptTrustStore()
    issuer = GatewayReceiptIssuer.generate()
    with pytest.raises(ReceiptError):
        store.add_key("k", issuer.public_key,
                      not_before_ms=2000, not_after_ms=1000)
    with pytest.raises(ReceiptError):
        store.revoke("missing")
    with pytest.raises(ReceiptError):
        store.remove("missing")


def test_trust_store_active_key_ids() -> None:
    store = ReceiptTrustStore()
    a = GatewayReceiptIssuer.generate(key_id="k-a")
    b = GatewayReceiptIssuer.generate(key_id="k-b")
    store.add_issuer(a, not_after_ms=100)
    store.add_issuer(b)
    assert set(store.active_key_ids(at_time_ms=50)) == {"k-a", "k-b"}
    assert store.active_key_ids(at_time_ms=150) == ["k-b"]


# ------------------------------------------------------------- receipt store


def _stored(staging_id="s1") -> IssuedReceipt:
    issuer, receipt = _issue()
    return IssuedReceipt(
        staging_id=staging_id, packet_id="pkt", device_id=DEVICE,
        wire_sha256=PACKET_HASH, disposition="ACCEPT", receipt=receipt,
        issuer_id=issuer.issuer_id, key_id=issuer.key_id,
        issued_at_ms=1,
    )


def test_in_memory_receipt_store() -> None:
    store = InMemoryReceiptStore()
    rec = _stored()
    store.save(rec)
    assert store.get("s1") is rec
    assert store.get("missing") is None
    with pytest.raises(ReceiptError):
        store.save(_stored())  # duplicate staging_id rejected


# ------------------------------------------------- worker issuance integration


class StubModel:
    model_version = "stub/1.0"

    def __init__(self, p: float) -> None:
        self._p = p

    def predict_proba_suspicious(self, vector):
        return self._p

    def predict(self, vector, *, threshold=0.5):
        return "SUSPICIOUS" if self._p >= threshold else "TRUSTED"


class _FakeSession:
    def commit(self): pass
    def rollback(self): pass
    def close(self): pass


def _factory():
    return _FakeSession()


def _make_service(suspicious_prob=0.1):
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, DEVICE)
    cert = ca.issue_device_certificate(csr, DEVICE).certificate
    registry = DeviceRegistry()
    registry.register_device(DEVICE, ZONE)
    registry.register_certificate(DEVICE, cert)
    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    gate = CryptographicGate(
        verifier,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=ReplayGuard(),
    )
    extractor = BehavioralFeatureExtractor()
    model = StubModel(suspicious_prob)
    f = extractor.extract(device_id=DEVICE, observed_at=NOW,
                          boot_id="b", packet_size_bytes=100)
    prep = FeaturePreprocessor().fit([f])
    service = C4TrustService(gate, extractor, model=model,
                             model_preprocessor=prep)
    sim = DeviceSimulator(DEVICE, ZONE, key, cert)
    return service, sim


def _raw(sim, **kw) -> bytes:
    return json.dumps(sim.sign_telemetry(**kw).envelope).encode()


def _stage(store, data: bytes, staging_id: str):
    rec = InboxRecord(
        staging_id=staging_id,
        raw_envelope=data,
        received_at=NOW,
        expected_device_id=DEVICE,
        expected_zone=ZONE,
        source_origin=SourceOrigin.SIMULATED,
        correlation_id="test",
        max_attempts=3,
    )
    assert store.enqueue(rec)
    return rec


def _worker(service, store, issuer, receipts):
    return InboxWorker(
        service, store, _factory,
        worker_id="w1", replay_guard=service.replay_guard,
        publisher=lambda event, packet, session: None,
        receipt_issuer=issuer, receipt_store=receipts,
    )


def _check_receipt(store_receipts, issuer, staging_id, disposition,
                   raw_envelope):
    issued = store_receipts.get(staging_id)
    assert issued is not None
    assert issued.disposition == disposition
    assert issued.staging_id == staging_id
    fields = verify_receipt(
        issued.receipt, {issuer.key_id: issuer.public_key}
    )
    assert fields.device_id == DEVICE
    assert fields.disposition == disposition
    assert fields.wire_sha256 == hashlib.sha256(raw_envelope).digest()
    packet = json.loads(raw_envelope)
    assert fields.packet_id == packet["signed_fields"]["packet_id"]
    return issued


def test_worker_issues_receipt_on_accept() -> None:
    service, sim = _make_service()
    store = InMemoryInboxStore()
    receipts = InMemoryReceiptStore()
    issuer = GatewayReceiptIssuer.generate()
    data = _raw(sim, observed_at=NOW - timedelta(seconds=5))
    _stage(store, data, "rc1")
    worker = _worker(service, store, issuer, receipts)
    assessment = worker.process_next(NOW)
    assert assessment.routing_outcome is C4RoutingOutcome.ACCEPT
    _check_receipt(receipts, issuer, "rc1", "ACCEPT", data)


def test_worker_issues_receipt_on_quarantine() -> None:
    service, sim = _make_service(suspicious_prob=0.9)
    store = InMemoryInboxStore()
    receipts = InMemoryReceiptStore()
    issuer = GatewayReceiptIssuer.generate()
    data = _raw(sim, observed_at=NOW - timedelta(seconds=5))
    _stage(store, data, "rc2")
    worker = _worker(service, store, issuer, receipts)
    assessment = worker.process_next(NOW)
    assert assessment.routing_outcome is C4RoutingOutcome.QUARANTINE
    _check_receipt(receipts, issuer, "rc2", "QUARANTINE", data)


def test_worker_issues_receipt_on_reject() -> None:
    service, sim = _make_service()
    store = InMemoryInboxStore()
    receipts = InMemoryReceiptStore()
    issuer = GatewayReceiptIssuer.generate()
    data = _raw(sim, observed_at=NOW - timedelta(hours=2))  # stale -> REJECT
    _stage(store, data, "rc3")
    worker = _worker(service, store, issuer, receipts)
    assessment = worker.process_next(NOW)
    assert assessment.routing_outcome is C4RoutingOutcome.REJECT
    _check_receipt(receipts, issuer, "rc3", "REJECT", data)


def test_worker_issues_receipt_on_binding_rejection() -> None:
    service, sim = _make_service()
    store = InMemoryInboxStore()
    receipts = InMemoryReceiptStore()
    issuer = GatewayReceiptIssuer.generate()
    data = _raw(sim, observed_at=NOW - timedelta(seconds=5))
    rec = InboxRecord(
        staging_id="rc4", raw_envelope=data, received_at=NOW,
        expected_device_id="OTHER-DEV", expected_zone=ZONE,
        source_origin=SourceOrigin.SIMULATED, correlation_id="t",
        max_attempts=3,
    )
    assert store.enqueue(rec)
    worker = _worker(service, store, issuer, receipts)
    worker.process_next(NOW)
    assert store.get("rc4").status is InboxStatus.REJECTED
    issued = receipts.get("rc4")
    assert issued is not None and issued.disposition == "REJECT"
    fields = verify_receipt(issued.receipt, {issuer.key_id: issuer.public_key})
    assert fields.device_id == "OTHER-DEV"


def test_no_receipt_for_malformed_packet() -> None:
    service, sim = _make_service()
    store = InMemoryInboxStore()
    receipts = InMemoryReceiptStore()
    issuer = GatewayReceiptIssuer.generate()
    _stage(store, b"{not json", "rc5")
    worker = _worker(service, store, issuer, receipts)
    worker.process_next(NOW)
    assert store.get("rc5").status is InboxStatus.FAILED
    assert receipts.get("rc5") is None


def test_worker_without_receipt_config_unchanged() -> None:
    service, sim = _make_service()
    store = InMemoryInboxStore()
    data = _raw(sim, observed_at=NOW - timedelta(seconds=5))
    _stage(store, data, "rc6")
    worker = InboxWorker(service, store, _factory, worker_id="w1",
                         replay_guard=service.replay_guard,
                         publisher=lambda event, packet, session: None)
    assert worker.process_next(NOW) is not None
    assert store.get("rc6").status is InboxStatus.ACCEPTED


def test_receipt_store_failure_does_not_affect_decision() -> None:
    class BrokenStore:
        def save(self, record):
            raise RuntimeError("receipt db down")
        def get(self, staging_id):
            return None

    service, sim = _make_service()
    store = InMemoryInboxStore()
    issuer = GatewayReceiptIssuer.generate()
    data = _raw(sim, observed_at=NOW - timedelta(seconds=5))
    _stage(store, data, "rc7")
    worker = _worker(service, store, issuer, BrokenStore())
    assessment = worker.process_next(NOW)
    assert assessment.routing_outcome is C4RoutingOutcome.ACCEPT
    assert store.get("rc7").status is InboxStatus.ACCEPTED
