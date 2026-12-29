"""Gateway-to-backend forwarder — GNXPKT1 uplink -> GNXRCPT1 downlink."""

import hashlib

from components.c4_trust.gateway_forwarder import GatewayForwarder
from components.c4_trust.gateway_receipt import (
    GatewayReceiptIssuer,
    verify_receipt,
)
from components.c4_trust.packet_envelope import MAX_ENVELOPE_BYTES


class FakeTransport:
    """Scripted backend: POST stages, GET returns queued statuses."""

    def __init__(self):
        self.posts = []
        self.gets = []
        self._statuses = {}  # staging_id -> list of status payloads
        self._next = 0
        self.post_status = 202
        self.get_status = 200

    def post(self, path, body):
        self.posts.append((path, body))
        if self.post_status != 202:
            return self.post_status, None
        self._next += 1
        staging_id = f"c4stage-{self._next:032x}"
        return 202, {"staging_id": staging_id, "status": "PENDING"}

    def get(self, path):
        self.gets.append(path)
        if self.get_status != 200:
            return self.get_status, None
        staging_id = path.rsplit("/", 1)[-1]
        queue = self._statuses.get(staging_id)
        if not queue:
            return 200, {"staging_id": staging_id, "status": "PENDING"}
        if len(queue) == 1:
            return 200, queue[0]
        return 200, queue.pop(0)

    def enqueue(self, staging_id, payload):
        self._statuses.setdefault(staging_id, []).append(payload)


def _receipt_payload(issuer, staging_id, envelope):
    wire_sha = hashlib.sha256(envelope).digest()
    receipt = issuer.issue(
        device_id="DEV-1",
        packet_id="pkt-1",
        receipt_id=staging_id,
        wire_sha256=wire_sha,
        disposition="ACCEPT",
        issued_at_ms=1_700_000_000_000,
    )
    return {
        "staging_id": staging_id,
        "status": "ACCEPTED",
        "receipt": {
            "format": "GNXRCPT1",
            "issuer_id": issuer.issuer_id,
            "key_id": issuer.key_id,
            "disposition": "ACCEPT",
            "packet_id": "pkt-1",
            "issued_at_ms": 1_700_000_000_000,
            "data_hex": receipt.hex(),
        },
    }


ENVELOPE = b'{"envelope_version":"c4pkt/1","packet_id":"pkt-1"}'


def test_forward_stages_and_deduplicates():
    transport = FakeTransport()
    fw = GatewayForwarder(transport)
    r1 = fw.forward("radio-7", ENVELOPE)
    assert r1.status == "STAGED" and r1.staging_id
    r2 = fw.forward("radio-7", ENVELOPE)
    assert r2.status == "DEDUPLICATED" and r2.staging_id == r1.staging_id
    assert len(transport.posts) == 1  # no duplicate staging row
    # Same bytes from a different radio address is a different pending.
    r3 = fw.forward("radio-8", ENVELOPE)
    assert r3.status == "STAGED" and r3.staging_id != r1.staging_id


def test_poll_returns_verified_receipt_bytes():
    issuer = GatewayReceiptIssuer.generate()
    transport = FakeTransport()
    fw = GatewayForwarder(transport)
    result = fw.forward("radio-7", ENVELOPE)
    staging_id = result.staging_id

    # First poll: still PENDING -> nothing ready, entry kept.
    assert fw.poll_due() == []
    assert fw.pending_count == 1

    # Terminal disposition with GNXRCPT1 -> receipt bytes returned.
    transport.enqueue(staging_id, _receipt_payload(issuer, staging_id, ENVELOPE))
    # FakeTransport pops queued payloads; first get returns PENDING default
    # only when queue empty — enqueue makes next get return the payload.
    ready = fw.poll_due()
    assert len(ready) == 1
    down = ready[0]
    assert down.radio_address == "radio-7"
    assert down.staging_id == staging_id
    assert down.receipt_bytes.startswith(b"GNXRCPT1")
    fields = verify_receipt(
        down.receipt_bytes, {issuer.key_id: issuer.public_key},
    )
    assert fields.packet_id == "pkt-1"
    assert fields.disposition == "ACCEPT"
    assert fw.pending_count == 0


def test_terminal_without_receipt_drops_pending():
    transport = FakeTransport()
    fw = GatewayForwarder(transport)
    result = fw.forward("radio-7", ENVELOPE)
    transport.enqueue(result.staging_id, {
        "staging_id": result.staging_id,
        "status": "FAILED",
        "error_code": "bad_signature",
    })
    assert fw.poll_due() == []
    assert fw.pending_count == 0
    # Device retry re-forwards cleanly.
    assert fw.forward("radio-7", ENVELOPE).status == "STAGED"


def test_oversize_and_empty_rejected():
    transport = FakeTransport()
    fw = GatewayForwarder(transport)
    assert fw.forward("radio-7", b"").status == "REJECTED"
    assert fw.forward("radio-7", b"x" * (MAX_ENVELOPE_BYTES + 1)).status == "REJECTED"
    assert fw.forward("", ENVELOPE).status == "REJECTED"
    assert transport.posts == []


def test_backend_refusal_and_rate_limit():
    transport = FakeTransport()
    fw = GatewayForwarder(transport)
    transport.post_status = 503
    assert fw.forward("radio-7", ENVELOPE).status == "REJECTED"
    transport.post_status = 429
    assert "rate limited" in fw.forward("radio-7", ENVELOPE).detail
    transport.post_status = 202
    assert fw.forward("radio-7", ENVELOPE).status == "STAGED"


def test_pending_table_flood_fails_closed():
    transport = FakeTransport()
    fw = GatewayForwarder(transport, max_pending=3)
    for i in range(3):
        assert fw.forward(f"radio-{i}", ENVELOPE + bytes([i])).status == "STAGED"
    assert fw.pending_count == 3
    # Fourth distinct envelope exceeds the bound -> REJECTED, no POST.
    posts_before = len(transport.posts)
    assert fw.forward("radio-x", ENVELOPE + b"flood").status == "REJECTED"
    assert len(transport.posts) == posts_before


def test_dedup_is_scoped_per_radio_address():
    transport = FakeTransport()
    fw = GatewayForwarder(transport)
    fw.forward("radio-1", ENVELOPE)
    # Same bytes, different sender -> independent staging (the backend
    # binding, not the gateway, decides legitimacy).
    r = fw.forward("radio-2", ENVELOPE)
    assert r.status == "STAGED"
    # Mutated byte -> not a duplicate.
    r2 = fw.forward("radio-1", ENVELOPE + b" ")
    assert r2.status == "STAGED"
    assert fw.pending_count == 3


def test_pending_expires():
    transport = FakeTransport()
    fw = GatewayForwarder(transport, pending_ttl_s=1.0)
    fw.forward("radio-7", ENVELOPE)
    assert fw.pending_count == 1
    # poll_due uses monotonic now; force expiry by ttl=0 path via _expire
    fw.pending_ttl_s = 0.0
    fw.poll_due()
    assert fw.pending_count == 0


def test_get_transport_error_keeps_pending():
    transport = FakeTransport()
    fw = GatewayForwarder(transport)
    fw.forward("radio-7", ENVELOPE)
    transport.get_status = 503
    assert fw.poll_due() == []
    assert fw.pending_count == 1
    transport.get_status = 200
    transport.enqueue(fw_pending_id(fw), {
        "staging_id": "x", "status": "FAILED",
    })
    fw.poll_due()
    assert fw.pending_count == 0


def fw_pending_id(fw):
    return next(iter(fw._pending))
