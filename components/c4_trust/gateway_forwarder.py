"""Gateway-to-backend forwarding for C4 telemetry.

The gateway is an OPAQUE RELAY. It never parses, validates or trusts
envelope content: reassembled GNXPKT1 bytes are POSTed verbatim to the
Core ingest endpoint, the staging status is polled until a terminal
security disposition, and the raw GNXRCPT1 receipt bytes
(``receipt.data_hex``) are returned for LoRa downlink fragmentation
(GNXLR01, see firmware/common/c4_security/LORA.md).

Trust boundary
--------------
- Uplink authenticity is enforced by the device signature inside the
  envelope, verified backend-side. The gateway adds no trust.
- Downlink authenticity is the GNXRCPT1 signature, verified on the
  device by ``c4_receipt_auth_verify`` against provisioned gateway keys.
- The gateway's own backend credential authorizes the *ingest binding*
  (device/zone/origin) resolved by Core; it does not impersonate the
  device.

Delivery model
--------------
- ``forward()`` deduplicates byte-identical envelopes per radio address
  while a staging is pending, so outbox retransmissions do not create
  duplicate inbox rows.
- ``poll_due()`` returns at most one receipt fetch per pending staging
  per call and removes the entry once a receipt is produced or the
  staging reaches a terminal state without one. A FAILED staging (no
  packet identity to bind) simply drops; the device outbox retries and
  the next ``forward()`` creates a fresh staging.
- Pending entries expire after ``pending_ttl_s``; expired entries are
  dropped and reported so operators can see forwarding stalls.

All HTTP goes through the injected ``BackendTransport`` so tests use a
fake and production uses ``HttpxBackendTransport``.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from components.c4_trust.packet_envelope import MAX_ENVELOPE_BYTES

INGEST_PATH = "/api/v1/telemetry/ingest"
TERMINAL_STATUSES = frozenset({"ACCEPTED", "QUARANTINED", "REJECTED"})


class GatewayForwardError(Exception):
    """Forwarding contract violation (oversize, malformed response)."""


class BackendTransport(Protocol):
    """Minimal HTTP surface the forwarder needs. Implementations must
    return (status_code, parsed_json_or_None). Auth headers are already
    bound by the implementation — the forwarder never sees credentials."""

    def post(self, path: str, body: bytes) -> tuple[int, dict | None]: ...
    def get(self, path: str) -> tuple[int, dict | None]: ...


class HttpxBackendTransport:
    """httpx-backed transport for the Core ingest API.

    ``headers`` carries the gateway's backend credential (e.g. an
    Authorization bearer token issued by Core for the ingest binding).
    ``timeout_s`` bounds every call; the forwarder itself adds no retry.
    """

    def __init__(
        self,
        base_url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        import httpx

        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                **(headers or {}),
            },
            timeout=timeout_s,
        )

    def post(self, path: str, body: bytes) -> tuple[int, dict | None]:
        response = self._client.post(path, content=body)
        return response.status_code, _json_or_none(response)

    def get(self, path: str) -> tuple[int, dict | None]:
        response = self._client.get(path)
        return response.status_code, _json_or_none(response)

    def close(self) -> None:
        self._client.close()


def _json_or_none(response: Any) -> dict | None:
    try:
        payload = response.json()
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


@dataclass(frozen=True)
class DownlinkReceipt:
    """A complete GNXRCPT1 receipt ready for radio downlink."""

    radio_address: str
    staging_id: str
    receipt_bytes: bytes


@dataclass
class _Pending:
    radio_address: str
    staging_id: str
    envelope_sha256: str
    submitted_at: float
    polls: int = 0


@dataclass
class ForwardResult:
    """Outcome of one forward attempt."""

    status: str  # "STAGED" | "DEDUPLICATED" | "REJECTED"
    staging_id: str | None = None
    detail: str = ""


@dataclass
class GatewayForwarder:
    """Serialized forwarder: one owner, call from a single thread or
    guard externally. ``pending_ttl_s`` bounds how long a staging may
    stay unresolved before the entry is dropped."""

    transport: BackendTransport
    pending_ttl_s: float = 900.0
    max_pending: int = 256
    _pending: dict[str, _Pending] = field(default_factory=dict)
    _dedup: dict[tuple[str, str], str] = field(default_factory=dict)

    # -- uplink ------------------------------------------------------

    def forward(self, radio_address: str, envelope: bytes) -> ForwardResult:
        """Stage one reassembled envelope for backend processing.

        ``radio_address`` is the caller's opaque link address for the
        device the envelope arrived from; the forwarder never inspects
        it. Returns STAGED with the staging id, DEDUPLICATED when an
        identical envelope for the same address is already pending, or
        REJECTED for oversize/transport-level refusal.
        """
        if (
            not isinstance(radio_address, str)
            or not 1 <= len(radio_address) <= 128
        ):
            return ForwardResult("REJECTED", detail="invalid radio address")
        if not isinstance(envelope, (bytes, bytearray)) or not envelope:
            return ForwardResult("REJECTED", detail="empty envelope")
        if len(envelope) > MAX_ENVELOPE_BYTES:
            return ForwardResult("REJECTED", detail="envelope too large")

        envelope = bytes(envelope)
        envelope_sha = hashlib.sha256(envelope).hexdigest()
        dedup_key = (radio_address, envelope_sha)
        existing = self._dedup.get(dedup_key)
        if existing is not None and existing in self._pending:
            return ForwardResult(
                "DEDUPLICATED", staging_id=existing,
                detail="identical envelope already pending",
            )

        if len(self._pending) >= self.max_pending:
            self._expire_pending(time.monotonic())
            if len(self._pending) >= self.max_pending:
                return ForwardResult(
                    "REJECTED", detail="pending table full",
                )

        status, payload = self.transport.post(INGEST_PATH, envelope)
        if status == 202 and payload and payload.get("staging_id"):
            staging_id = str(payload["staging_id"])
            self._pending[staging_id] = _Pending(
                radio_address=radio_address,
                staging_id=staging_id,
                envelope_sha256=envelope_sha,
                submitted_at=time.monotonic(),
            )
            self._dedup[dedup_key] = staging_id
            return ForwardResult("STAGED", staging_id=staging_id)
        if status == 429:
            return ForwardResult(
                "REJECTED", detail="backend rate limited",
            )
        return ForwardResult(
            "REJECTED",
            detail=f"backend refused staging (http {status})",
        )

    # -- downlink -----------------------------------------------------

    def poll_due(self, *, now: float | None = None) -> list[DownlinkReceipt]:
        """Poll every pending staging once; return ready receipts.

        Entries whose staging reached a terminal disposition produce a
        DownlinkReceipt carrying the raw GNXRCPT1 bytes. Entries that
        terminated without a receipt, failed outright, or exceeded
        ``pending_ttl_s`` are dropped. Transport errors leave the entry
        pending for the next poll.
        """
        now = time.monotonic() if now is None else now
        self._expire_pending(now)
        ready: list[DownlinkReceipt] = []
        for staging_id in list(self._pending):
            pending = self._pending.get(staging_id)
            if pending is None:
                continue
            status, payload = self.transport.get(
                f"{INGEST_PATH}/{staging_id}"
            )
            pending.polls += 1
            if status == 404:
                self._drop(staging_id)
                continue
            if status != 200 or not payload:
                continue  # transient; retry next poll
            row_status = payload.get("status")
            receipt = payload.get("receipt")
            if (
                row_status in TERMINAL_STATUSES
                and isinstance(receipt, dict)
                and receipt.get("format") == "GNXRCPT1"
                and isinstance(receipt.get("data_hex"), str)
            ):
                try:
                    receipt_bytes = bytes.fromhex(receipt["data_hex"])
                except ValueError:
                    self._drop(staging_id)
                    continue
                ready.append(DownlinkReceipt(
                    radio_address=pending.radio_address,
                    staging_id=staging_id,
                    receipt_bytes=receipt_bytes,
                ))
                self._drop(staging_id)
            elif row_status in TERMINAL_STATUSES or row_status == "FAILED":
                # Terminal with no receipt (e.g. pre-assessment failure):
                # nothing to send down; the device outbox will retry.
                self._drop(staging_id)
        return ready

    # -- introspection --------------------------------------------------

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def _drop(self, staging_id: str) -> None:
        pending = self._pending.pop(staging_id, None)
        if pending is not None:
            self._dedup.pop(
                (pending.radio_address, pending.envelope_sha256), None
            )

    def _expire_pending(self, now: float) -> None:
        for staging_id, pending in list(self._pending.items()):
            if now - pending.submitted_at >= self.pending_ttl_s:
                self._drop(staging_id)
