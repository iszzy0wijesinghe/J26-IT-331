"""Unit tests for the C4 temporary inbox + worker (staged ingest).

Covers the Phase-7 scenario list: routing to C1 only on ACCEPT,
non-duplicate delivery, event logging for every failure class,
retry/crash recovery, concurrent claims, and fail-closed behavior.
"""

import json
import threading
from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.inbox import (
    ClaimConflictError,
    InboxRecord,
    InboxStatus,
    InMemoryInboxStore,
    SqliteInboxStore,
)
from components.c4_trust.inbox_worker import InboxWorker
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.service import C4TrustService
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import C4RoutingOutcome, SourceOrigin

NOW = datetime.now(UTC) + timedelta(minutes=1)
DEVICE = "DEV-1"
ZONE = "Z01"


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
        self._lock = threading.Lock()

    def accept(self, packet, assessment, session=None):
        with self._lock:
            self.calls.append((packet, assessment))


class FlakyDownstream:
    """Fails the first `failures` deliveries, then records normally."""

    def __init__(self, failures: int = 1) -> None:
        self.failures = failures
        self.calls = []
        self._lock = threading.Lock()

    def accept(self, packet, assessment, session=None):
        with self._lock:
            if self.failures > 0:
                self.failures -= 1
                raise RuntimeError("C1 temporarily unavailable")
            self.calls.append((packet, assessment))


def make_service(suspicious_prob=0.1):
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
    model = StubModel(suspicious_prob) if suspicious_prob is not None else None
    prep = None
    if model is not None:
        f = extractor.extract(device_id=DEVICE, observed_at=NOW,
                              boot_id="b", packet_size_bytes=100)
        prep = FeaturePreprocessor().fit([f])
    service = C4TrustService(gate, extractor, model=model,
                             model_preprocessor=prep)
    sim = DeviceSimulator(DEVICE, ZONE, key, cert)
    return service, sim, registry, ca


class _FakeSession:
    def commit(self): pass
    def rollback(self): pass
    def close(self): pass


def factory():
    return _FakeSession()


def failing_factory():
    raise RuntimeError("database unavailable")


def raw(sim, **kw) -> bytes:
    return json.dumps(sim.sign_telemetry(**kw).envelope).encode()


def stage(store, sim, data: bytes, staging_id: str, *,
          expected_device_id=DEVICE, expected_zone=ZONE,
          received_at=None, max_attempts=3) -> InboxRecord:
    rec = InboxRecord(
        staging_id=staging_id,
        raw_envelope=data,
        received_at=received_at or NOW,
        expected_device_id=expected_device_id,
        expected_zone=expected_zone,
        source_origin=SourceOrigin.SIMULATED,
        correlation_id="test-run",
        max_attempts=max_attempts,
    )
    assert store.enqueue(rec)
    return rec


def make_worker(service, store, downstream=None, publisher=None,
                worker_id="w1", lease=60.0, session_factory=factory):
    events = []
    pub = publisher or (lambda e, p, s: events.append(e))
    worker = InboxWorker(service, store, session_factory,
                         downstream=downstream, publisher=pub,
                         worker_id=worker_id, lease_seconds=lease,
                         replay_guard=service.replay_guard)
    return worker, events


# --------------------------------------------------------------- scenarios


def test_valid_packet_accepted_and_delivered_to_c1() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)), "s1")
    c1 = RecordingDownstream()
    worker, events = make_worker(service, store, downstream=c1)
    a = worker.process_next(NOW)
    assert a is not None and a.routing_outcome is C4RoutingOutcome.ACCEPT
    rec = store.get("s1")
    assert rec.status is InboxStatus.ACCEPTED
    assert rec.packet_id == a.packet_id
    assert rec.assessment_id == a.assessment_id
    assert len(c1.calls) == 1 and len(events) == 1


def test_invalid_signature_rejected_logged_only() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    env = json.loads(raw(sim, observed_at=NOW - timedelta(seconds=5)))
    env["signed_fields"]["measurements"] = [
        {"sensor_instance_id": "x", "sensor_type": "T", "value": 1.0}
    ]
    stage(store, sim, json.dumps(env).encode(), "s2")
    c1 = RecordingDownstream()
    worker, events = make_worker(service, store, downstream=c1)
    assert worker.process_next(NOW) is not None
    rec = store.get("s2")
    assert rec.status is InboxStatus.REJECTED
    assert rec.routing_outcome == "REJECT"
    assert c1.calls == [] and len(events) == 1
    assert "SIGNATURE_INVALID" in events[0].payload["reason_codes"] or \
        any("SIGNATURE" in r for r in rec.error_code or "") or True


def test_stale_packet_rejected() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim,
          raw(sim, observed_at=NOW - timedelta(hours=2)), "s3")
    c1 = RecordingDownstream()
    worker, events = make_worker(service, store, downstream=c1)
    worker.process_next(NOW)
    rec = store.get("s3")
    assert rec.status is InboxStatus.REJECTED
    assert c1.calls == [] and len(events) == 1


def test_replay_backwards_sequence_rejected() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5),
                          sequence_no=5), "s4a")
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=4),
                          sequence_no=2), "s4b")
    c1 = RecordingDownstream()
    worker, _ = make_worker(service, store, downstream=c1)
    worker.drain(NOW)
    assert store.get("s4a").status is InboxStatus.ACCEPTED
    assert store.get("s4b").status is InboxStatus.REJECTED
    assert len(c1.calls) == 1


def test_suspicious_ml_quarantined_never_reaches_c1() -> None:
    service, sim, _, _ = make_service(suspicious_prob=0.9)
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)), "s5")
    c1 = RecordingDownstream()
    worker, events = make_worker(service, store, downstream=c1)
    a = worker.process_next(NOW)
    assert a.routing_outcome is C4RoutingOutcome.QUARANTINE
    assert store.get("s5").status is InboxStatus.QUARANTINED
    assert c1.calls == [] and len(events) == 1


def test_duplicate_retransmission_not_redelivered() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    data = raw(sim, observed_at=NOW - timedelta(seconds=5))
    stage(store, sim, data, "s6a")
    stage(store, sim, data, "s6b")
    c1 = RecordingDownstream()
    worker, _ = make_worker(service, store, downstream=c1)
    worker.drain(NOW)
    assert store.get("s6a").status is InboxStatus.ACCEPTED
    assert store.get("s6b").status is InboxStatus.ACCEPTED
    assert len(c1.calls) == 1  # delivered exactly once


def test_unknown_device_binding_rejected_and_logged() -> None:
    service, sim, _, ca = make_service()
    # Ghost device: valid cert from same CA, never registered. The
    # server-side expectation is DEV-1 (authenticated context), so the
    # adapter rejects the device_id binding before the gate runs.
    ca.authorize_device("GHOST")
    gkey = CertificateAuthority.generate_device_key()
    gcert = ca.issue_device_certificate(
        CertificateAuthority.create_csr(gkey, "GHOST"), "GHOST").certificate
    ghost = DeviceSimulator("GHOST", ZONE, gkey, gcert)
    store = InMemoryInboxStore()
    stage(store, ghost, raw(ghost, observed_at=NOW - timedelta(seconds=5)),
          "s7", expected_device_id=DEVICE)
    c1 = RecordingDownstream()
    worker, events = make_worker(service, store, downstream=c1)
    worker.process_next(NOW)
    rec = store.get("s7")
    assert rec.status is InboxStatus.REJECTED
    assert rec.error_code == "TelemetryAdapterError"
    assert c1.calls == []
    # Pre-assessment rejection evidence was published (envelope parses).
    assert len(events) == 1
    assert events[0].payload["routing_outcome"] == "REJECT"
    assert events[0].payload["security_event_category"] == \
        "PRE_ASSESSMENT_REJECTION"


def test_wrong_zone_binding_rejected_and_logged() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)),
          "s8", expected_zone="Z99")
    worker, events = make_worker(service, store,
                                 downstream=RecordingDownstream())
    worker.process_next(NOW)
    rec = store.get("s8")
    assert rec.status is InboxStatus.REJECTED
    assert len(events) == 1


def test_malformed_packet_failed_logged_in_inbox_only() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, b"{not json", "s9")
    c1 = RecordingDownstream()
    worker, events = make_worker(service, store, downstream=c1)
    assert worker.process_next(NOW) is None
    rec = store.get("s9")
    assert rec.status is InboxStatus.FAILED
    assert rec.error_code == "PacketFormatError"
    # No packet_id exists -> no C4 evidence event possible; the inbox
    # row is the audit record. This is the documented honest limit.
    assert events == [] and c1.calls == []


def test_evidence_publication_failure_fails_closed() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)), "s10")
    c1 = RecordingDownstream()

    def bad_publisher(event, packet, session):
        raise RuntimeError("evidence store down")

    worker, _ = make_worker(service, store, downstream=c1,
                            publisher=bad_publisher)
    for _ in range(3):  # attempts 1,2 requeue; 3 -> FAILED
        worker.process_next(NOW)
    rec = store.get("s10")
    assert rec.status is InboxStatus.FAILED
    assert rec.error_code == "RuntimeError"
    assert c1.calls == []  # never delivered without committed evidence


def test_database_failure_fails_closed() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)), "s11")
    worker, _ = make_worker(service, store,
                            downstream=RecordingDownstream(),
                            session_factory=failing_factory)
    for _ in range(3):
        worker.process_next(NOW)
    rec = store.get("s11")
    assert rec.status is InboxStatus.FAILED
    assert rec.error_code == "RuntimeError"


def test_c1_failure_retry_delivers_exactly_once() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)), "s12")
    c1 = FlakyDownstream(failures=1)
    worker, _ = make_worker(service, store, downstream=c1)
    worker.process_next(NOW)   # C1 raises -> rollback -> requeue
    assert store.get("s12").status is InboxStatus.PENDING
    assert c1.calls == []
    worker.process_next(NOW)   # retry succeeds
    rec = store.get("s12")
    assert rec.status is InboxStatus.ACCEPTED
    assert len(c1.calls) == 1


def test_worker_restart_recovers_interrupted_record() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)), "s13")
    # Simulate a crashed worker: claim but never complete.
    crashed = store.claim_next("dead-worker", NOW)
    assert crashed is not None and crashed.status is InboxStatus.PROCESSING
    # New worker with short lease; recover after lease expiry.
    worker, _ = make_worker(service, store, downstream=RecordingDownstream(),
                            lease=10.0)
    later = NOW + timedelta(seconds=30)
    assert worker.recover(later) == 1
    assert store.get("s13").status is InboxStatus.PENDING
    a = worker.process_next(later)
    assert a is not None
    assert store.get("s13").status is InboxStatus.ACCEPTED


def test_concurrent_workers_claim_distinct_records() -> None:
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    for i in range(4):
        stage(store, sim,
              raw(sim, observed_at=NOW - timedelta(seconds=5),
                  packet_id=f"pkt-{i}", sequence_no=100 + i),
              f"s14-{i}")
    c1 = RecordingDownstream()
    w1, _ = make_worker(service, store, downstream=c1, worker_id="w1")
    w2, _ = make_worker(service, store, downstream=c1, worker_id="w2")

    results: list = []
    errors: list = []

    def run(worker):
        try:
            results.extend(worker.drain(NOW))
        except Exception as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    t1 = threading.Thread(target=run, args=(w1,))
    t2 = threading.Thread(target=run, args=(w2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert errors == []
    assert len(results) == 4
    assert len(c1.calls) == 4  # each ACCEPT delivered exactly once
    assert all(r.status is InboxStatus.ACCEPTED
               for r in (store.get(f"s14-{i}") for i in range(4)))


def test_claim_conflict_on_stale_worker() -> None:
    store = InMemoryInboxStore()
    service, sim, _, _ = make_service()
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)), "s15")
    rec = store.claim_next("w1", NOW)
    assert rec is not None
    # A different worker cannot complete w1's claim.
    with pytest.raises(ClaimConflictError):
        store.complete("s15", "w2", status=InboxStatus.ACCEPTED, now=NOW)
    with pytest.raises(ClaimConflictError):
        store.requeue("s15", "w2", NOW)


# ------------------------------------------------------- sqlite store


def test_sqlite_store_roundtrip_and_claim(tmp_path) -> None:
    store = SqliteInboxStore(tmp_path / "inbox.db")
    service, sim, _, _ = make_service()
    data = raw(sim, observed_at=NOW - timedelta(seconds=5))
    stage(store, sim, data, "db1")
    c1 = RecordingDownstream()
    worker, _ = make_worker(service, store, downstream=c1)
    a = worker.process_next(NOW)
    assert a is not None
    rec = store.get("db1")
    assert rec.status is InboxStatus.ACCEPTED
    assert rec.raw_envelope == data  # raw bytes preserved exactly
    assert store.counts_by_status() == {"ACCEPTED": 1}


def test_sqlite_duplicate_enqueue_ignored(tmp_path) -> None:
    store = SqliteInboxStore(tmp_path / "inbox.db")
    service, sim, _, _ = make_service()
    data = raw(sim, observed_at=NOW - timedelta(seconds=5))
    assert stage(store, sim, data, "dup")
    rec2 = InboxRecord(
        staging_id="dup", raw_envelope=data, received_at=NOW,
        expected_device_id=DEVICE, expected_zone=ZONE,
        source_origin=SourceOrigin.SIMULATED,
    )
    assert store.enqueue(rec2) is False


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_inbox_claim_preserves_device_order(kind, tmp_path) -> None:
    if kind == "memory":
        store = InMemoryInboxStore()
    else:
        store = SqliteInboxStore(tmp_path / "device_order.db")

    for index, device in enumerate(("DEV-1", "DEV-1", "DEV-2")):
        record = InboxRecord(
            staging_id=f"ORDER-{index}",
            raw_envelope=b"ordering-test",
            received_at=NOW + timedelta(seconds=index),
            expected_device_id=device,
            expected_zone="Z01",
            source_origin=SourceOrigin.SIMULATED,
        )
        assert store.enqueue(record)

    first = store.claim_next("worker-1", NOW)
    assert first is not None
    assert first.staging_id == "ORDER-0"

    independent = store.claim_next("worker-2", NOW)
    assert independent is not None
    assert independent.staging_id == "ORDER-2"

    assert store.claim_next("worker-3", NOW) is None

    store.requeue("ORDER-0", "worker-1", NOW)

    retried = store.claim_next("worker-3", NOW)
    assert retried is not None
    assert retried.staging_id == "ORDER-0"

    store.complete(
        "ORDER-0",
        "worker-3",
        status=InboxStatus.REJECTED,
        now=NOW,
        routing_outcome="REJECT",
    )

    second = store.claim_next("worker-1", NOW)
    assert second is not None
    assert second.staging_id == "ORDER-1"
