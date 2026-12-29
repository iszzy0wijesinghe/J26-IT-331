"""Inter-component pipeline: signed packet -> inbox worker -> GNXRCPT1
receipt -> gateway forwarder -> device-verifiable receipt bytes.

Exercises the Step 21-26 seams end to end at unit level: the same raw
envelope bytes a device transmits are staged, assessed by the real
C4TrustService/CryptographicGate, dispositioned, receipted by the real
GatewayReceiptIssuer, exposed through the same JSON shape the status
endpoint returns, and consumed by GatewayForwarder into bytes that
verify_receipt accepts.
"""

import hashlib
import json
from datetime import timedelta

from components.c4_trust.gateway_forwarder import GatewayForwarder
from components.c4_trust.gateway_receipt import (
    GatewayReceiptIssuer,
    InMemoryReceiptStore,
    verify_receipt,
)
from components.c4_trust.inbox import InboxStatus, InMemoryInboxStore
from components.c4_trust.inbox_worker import InboxWorker
from shared.enums import C4RoutingOutcome
from tests.unit.test_c4_inbox import (
    DEVICE,
    NOW,
    factory,
    make_service,
    raw,
    stage,
)


def _worker_with_receipts(service, store, issuer, receipt_store,
                          suspicious=0.1):
    worker = InboxWorker(
        service, store, factory,
        downstream=None, publisher=lambda e, p, s: None,
        worker_id="w-rcpt", lease_seconds=60.0,
        replay_guard=service.replay_guard,
        receipt_issuer=issuer,
        receipt_store=receipt_store,
    )
    return worker


def test_accept_produces_verifiable_receipt_end_to_end():
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    issuer = GatewayReceiptIssuer.generate()
    receipt_store = InMemoryReceiptStore()
    worker = _worker_with_receipts(service, store, issuer, receipt_store)

    envelope = raw(sim, observed_at=NOW - timedelta(seconds=5))
    stage(store, sim, envelope, "s-accept")
    assessment = worker.process_next(NOW)

    assert assessment is not None
    assert assessment.routing_outcome is C4RoutingOutcome.ACCEPT
    assert store.get("s-accept").status is InboxStatus.ACCEPTED

    issued = receipt_store.get("s-accept")
    assert issued is not None
    assert issued.disposition == "ACCEPT"
    assert issued.packet_id == assessment.packet_id
    assert issued.device_id == DEVICE
    assert issued.wire_sha256 == hashlib.sha256(envelope).digest()
    assert issued.receipt.startswith(b"GNXRCPT1")

    fields = verify_receipt(
        issued.receipt, {issuer.key_id: issuer.public_key},
    )
    assert fields.packet_id == assessment.packet_id
    assert fields.disposition == "ACCEPT"


def test_quarantine_produces_quarantine_receipt():
    service, sim, _, _ = make_service(suspicious_prob=0.9)
    store = InMemoryInboxStore()
    issuer = GatewayReceiptIssuer.generate()
    receipt_store = InMemoryReceiptStore()
    worker = _worker_with_receipts(service, store, issuer, receipt_store)

    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)),
          "s-quar")
    assessment = worker.process_next(NOW)

    assert assessment.routing_outcome is C4RoutingOutcome.QUARANTINE
    issued = receipt_store.get("s-quar")
    assert issued is not None and issued.disposition == "QUARANTINE"
    fields = verify_receipt(
        issued.receipt, {issuer.key_id: issuer.public_key},
    )
    assert fields.disposition == "QUARANTINE"


def test_reject_produces_reject_receipt():
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    issuer = GatewayReceiptIssuer.generate()
    receipt_store = InMemoryReceiptStore()
    worker = _worker_with_receipts(service, store, issuer, receipt_store)

    env = json.loads(raw(sim, observed_at=NOW - timedelta(seconds=5)))
    env["signed_fields"]["measurements"] = [
        {"sensor_instance_id": "x", "sensor_type": "T", "value": 1.0}
    ]
    stage(store, sim, json.dumps(env).encode(), "s-rej")
    worker.process_next(NOW)

    assert store.get("s-rej").status is InboxStatus.REJECTED
    issued = receipt_store.get("s-rej")
    assert issued is not None and issued.disposition == "REJECT"


def test_no_receipt_components_leaves_decision_unaffected():
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    worker = InboxWorker(
        service, store, factory,
        downstream=None, publisher=lambda e, p, s: None,
        worker_id="w-norcpt", replay_guard=service.replay_guard,
    )
    stage(store, sim, raw(sim, observed_at=NOW - timedelta(seconds=5)),
          "s-norcpt")
    assessment = worker.process_next(NOW)
    assert assessment.routing_outcome is C4RoutingOutcome.ACCEPT
    assert store.get("s-norcpt").status is InboxStatus.ACCEPTED


def test_forwarder_delivers_receipt_to_radio_address():
    """Full seam: worker-issued receipt -> status-shaped JSON ->
    GatewayForwarder -> DownlinkReceipt bytes that verify on device."""
    service, sim, _, _ = make_service()
    store = InMemoryInboxStore()
    issuer = GatewayReceiptIssuer.generate()
    receipt_store = InMemoryReceiptStore()
    worker = _worker_with_receipts(service, store, issuer, receipt_store)

    envelope = raw(sim, observed_at=NOW - timedelta(seconds=5))
    stage(store, sim, envelope, "s-e2e")
    worker.process_next(NOW)

    # Simulate the gateway forwarder: POST stages (the real staging_id
    # is already "s-e2e" in the store), GET serves the receipt.
    class _DirectTransport:
        def post(self, path, body):
            return 202, {"staging_id": "s-e2e", "status": "PENDING"}

        def get(self, path):
            issued = receipt_store.get("s-e2e")
            assert issued is not None
            status = {
                "ACCEPT": "ACCEPTED",
                "QUARANTINE": "QUARANTINED",
                "REJECT": "REJECTED",
            }[issued.disposition]
            return 200, {
                "staging_id": "s-e2e",
                "status": status,
                "receipt": {
                    "format": "GNXRCPT1",
                    "issuer_id": issued.issuer_id,
                    "key_id": issued.key_id,
                    "disposition": issued.disposition,
                    "packet_id": issued.packet_id,
                    "issued_at_ms": issued.issued_at_ms,
                    "data_hex": issued.receipt.hex(),
                },
            }

    fw = GatewayForwarder(_DirectTransport())
    result = fw.forward("radio-1", envelope)
    assert result.status == "STAGED"
    # First poll already sees the terminal disposition.
    ready = fw.poll_due()
    assert len(ready) == 1
    down = ready[0]
    assert down.radio_address == "radio-1"
    assert down.receipt_bytes == receipt_store.get("s-e2e").receipt
    fields = verify_receipt(
        down.receipt_bytes, {issuer.key_id: issuer.public_key},
    )
    assert fields.disposition == "ACCEPT"
