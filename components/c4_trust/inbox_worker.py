"""C4 inbox worker — drains the temporary inbox through the real pipeline.

For each claimed record the worker runs, inside ONE database transaction
per packet (owned by the caller-provided session factory):

    ingest_signed_packet  (parse -> adapter -> gate -> ML -> evidence)
      -> DownstreamSink.accept()   ONLY for ACCEPT, non-duplicate
      -> inbox status update        ACCEPTED / QUARANTINED / REJECTED

Failure semantics (fail closed)
-------------------------------
- ``PacketFormatError``      -> status FAILED, error detail stored.
  No C4 evidence event is possible: the EvidenceEvent contract requires
  a packet_id and a malformed envelope has none. The inbox row IS the
  audit record for unparseable input.
- ``TelemetryAdapterError``  -> status REJECTED + a manually built C4
  REJECT evidence event IS published when the envelope still parses
  (packet_id is available). This closes the "adapter failures are not
  logged" gap without fabricating an assessment.
- Any other exception (DB down, evidence publish failure, C1 delivery
  failure) -> transaction rolled back by ``session_scope``; the record
  is requeued while attempts remain, else FAILED. Nothing is marked
  processed and nothing reaches C1 unless the whole transaction commits.
- PROCESSING records whose claim lease expired are recovered to PENDING
  via :meth:`InboxWorker.recover`.

Concurrency
-----------
``store.claim_next`` is atomic; ``complete``/``requeue`` are guarded by
``claimed_by`` so a stale worker cannot overwrite a re-claimed record.

Note: pass ``replay_guard`` (``service.replay_guard``) so transient
failures roll back in-memory replay state together with the DB
transaction. With an in-memory guard shared by concurrent workers,
rollback is best-effort — production should use the durable
``SecurityStateStore``/Postgres replay store where replay state lives
inside the same transaction as evidence.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from components.c4_trust.gateway_receipt import (
    GatewayReceiptIssuer,
    IssuedReceipt,
    ReceiptStore,
    disposition_for_routing,
)
from components.c4_trust.inbox import (
    ClaimConflictError,
    InboxRecord,
    InboxStatus,
    InboxStore,
)
from components.c4_trust.ingest import DownstreamSink, ingest_signed_packet
from components.c4_trust.packet_envelope import (
    PacketFormatError,
    parse_envelope,
)
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.service import C4TrustService
from components.c4_trust.telemetry_adapter import TelemetryAdapterError
from database.session import session_scope
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.evidence import EvidenceEvent
from shared.enums import C4RoutingOutcome

_ROUTING_TO_STATUS = {
    C4RoutingOutcome.ACCEPT: InboxStatus.ACCEPTED,
    C4RoutingOutcome.QUARANTINE: InboxStatus.QUARANTINED,
    C4RoutingOutcome.REJECT: InboxStatus.REJECTED,
}


class InboxWorker:
    """Processes pending inbox records through the C4 trust pipeline."""

    def __init__(
        self,
        service: C4TrustService,
        store: InboxStore,
        session_factory: Callable[[], Any],
        *,
        downstream: DownstreamSink | None = None,
        publisher: Callable[..., Any] | None = None,
        worker_id: str = "c4-worker-1",
        lease_seconds: float = 60.0,
        replay_guard: ReplayGuard | None = None,
        receipt_issuer: GatewayReceiptIssuer | None = None,
        receipt_store: ReceiptStore | None = None,
    ) -> None:
        self._service = service
        self._store = store
        self._session_factory = session_factory
        self._downstream = downstream
        self._publisher = publisher
        self._replay = replay_guard
        self._receipt_issuer = receipt_issuer
        self._receipt_store = receipt_store
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds

    # -- public API ---------------------------------------------------------

    def recover(self, now: datetime | None = None) -> int:
        """Return expired PROCESSING claims to PENDING. Returns count."""
        return self._store.recover_expired(
            now or datetime.now(UTC), self.lease_seconds
        )

    def process_next(self, now: datetime | None = None) -> C4TrustAssessment | None:
        """Claim and process one pending record.

        Returns the assessment for assessed packets, or None when the
        inbox is empty or the record ended in a pre-assessment failure.
        Inspect ``store.get(staging_id)`` for the terminal status.
        """
        now = now or datetime.now(UTC)
        claimed, assessment = self._step(now)
        return assessment if claimed else None

    def _step(
        self, now: datetime | None
    ) -> tuple[bool, C4TrustAssessment | None]:
        """Claim + process one record. Returns (claimed, assessment)."""
        now = now or datetime.now(UTC)
        record = self._store.claim_next(self.worker_id, now)
        if record is None:
            return False, None
        # Snapshot in-memory replay state so a transient failure (DB,
        # evidence, C1) can roll it back together with the DB transaction.
        # Without this, a retried packet would look like a replay
        # duplicate and its C1 delivery would be silently suppressed.
        replay_state = (
            self._replay.export_state() if self._replay is not None else None
        )
        try:
            return True, self._process(record, now)
        except _PreAssessmentError as exc:
            self._handle_pre_assessment_failure(record, exc, now)
            return True, None
        except ClaimConflictError:
            # Lease expired mid-processing and another worker owns the
            # record now — leave it alone.
            return True, None
        except Exception as exc:  # transient: DB/evidence/C1 failure
            if replay_state is not None and self._replay is not None:
                try:
                    self._replay.import_state(replay_state)
                except Exception:
                    # State inconsistent — do NOT requeue; fail permanently
                    # rather than risk a silent duplicate-suppressed retry.
                    self._store.complete(
                        record.staging_id, self.worker_id,
                        status=InboxStatus.FAILED, now=now,
                        error_code="REPLAY_STATE_RESTORE_FAILED",
                        error_detail=str(exc)[:300],
                    )
                    return True, None
            self._handle_transient_failure(record, exc, now)
            return True, None

    def drain(self, now: datetime | None = None) -> list[C4TrustAssessment]:
        """Recover expired claims, then process until no claimable work
        remains. Returns the assessments produced."""
        self.recover(now)
        out: list[C4TrustAssessment] = []
        while True:
            claimed, assessment = self._step(now)
            if not claimed:
                break
            if assessment is not None:
                out.append(assessment)
        return out

    # -- internals ----------------------------------------------------------

    def _process(
        self, record: InboxRecord, now: datetime
    ) -> C4TrustAssessment:
        try:
            with session_scope(self._session_factory) as session:
                assessment = ingest_signed_packet(
                    self._service,
                    record.raw_envelope,
                    session=session,
                    received_at=record.received_at,
                    source_origin=record.source_origin,
                    expected_device_id=record.expected_device_id,
                    expected_zone=record.expected_zone,
                    at_time=record.received_at,
                    correlation_id=record.correlation_id,
                    downstream=self._downstream,
                    publisher=self._publisher,
                )
        except (PacketFormatError, TelemetryAdapterError) as exc:
            # Permanent input failures — retrying cannot help.
            raise _PreAssessmentError(exc) from exc
        self._store.complete(
            record.staging_id,
            self.worker_id,
            status=_ROUTING_TO_STATUS[assessment.routing_outcome],
            now=now,
            packet_id=assessment.packet_id,
            device_id=assessment.device_id,
            zone_id=record.expected_zone,
            assessment_id=assessment.assessment_id,
            routing_outcome=assessment.routing_outcome.value,
        )
        self._issue_receipt(
            record,
            packet_id=assessment.packet_id,
            device_id=record.expected_device_id,
            disposition=disposition_for_routing(assessment.routing_outcome),
            now=now,
        )
        return assessment

    def _handle_pre_assessment_failure(
        self, record: InboxRecord, exc: _PreAssessmentError, now: datetime
    ) -> None:
        if isinstance(exc.cause, TelemetryAdapterError):
            # Binding rejection: publish C4 REJECT evidence when the
            # envelope still parses (packet_id available for contract).
            # Best-effort: if publication itself fails, the inbox row
            # still records the rejection — never mask the outcome.
            try:
                self._publish_binding_rejection(record, exc.cause, now)
            except Exception:
                pass
            status = InboxStatus.REJECTED
        else:
            status = InboxStatus.FAILED
        self._store.complete(
            record.staging_id,
            self.worker_id,
            status=status,
            now=now,
            error_code=type(exc.cause).__name__,
            error_detail=str(exc.cause)[:500],
        )
        if status is InboxStatus.REJECTED:
            # Receipt only after the REJECT decision is durable.
            self._issue_receipt(
                record,
                packet_id=self._parse_packet_id(record),
                device_id=record.expected_device_id,
                disposition="REJECT",
                now=now,
            )

    def _handle_transient_failure(
        self, record: InboxRecord, exc: Exception, now: datetime
    ) -> None:
        if record.attempts >= record.max_attempts:
            self._store.complete(
                record.staging_id,
                self.worker_id,
                status=InboxStatus.FAILED,
                now=now,
                error_code=type(exc).__name__,
                error_detail=str(exc)[:500],
            )
        else:
            self._store.requeue(record.staging_id, self.worker_id, now)

    @staticmethod
    def _parse_packet_id(record: InboxRecord) -> str | None:
        try:
            return parse_envelope(record.raw_envelope).packet_id
        except PacketFormatError:
            return None

    def _issue_receipt(
        self,
        record: InboxRecord,
        *,
        packet_id: str | None,
        device_id: str,
        disposition: str,
        now: datetime,
    ) -> None:
        """Issue and persist a signed GNXRCPT1 receipt for a durable
        terminal decision.

        Called only AFTER ``store.complete`` has durably recorded the
        outcome, so a receipt can never assert a decision that was not
        committed. Receipt issuance is derived data: failures here must
        not roll back or mask the authoritative decision — the packet
        simply remains without a receipt (the device keeps retrying and
        backend idempotency handles duplicates).
        """
        if self._receipt_issuer is None or self._receipt_store is None:
            return
        if packet_id is None:
            return  # unparseable envelope: no packet identity to bind
        wire_sha256 = hashlib.sha256(record.raw_envelope).digest()
        issued_at_ms = int(now.timestamp() * 1000)
        issued = IssuedReceipt(
            staging_id=record.staging_id,
            packet_id=packet_id,
            device_id=device_id,
            wire_sha256=wire_sha256,
            disposition=disposition,
            receipt=self._receipt_issuer.issue(
                device_id=device_id,
                packet_id=packet_id,
                receipt_id=record.staging_id,
                wire_sha256=wire_sha256,
                disposition=disposition,
                issued_at_ms=issued_at_ms,
            ),
            issuer_id=self._receipt_issuer.issuer_id,
            key_id=self._receipt_issuer.key_id,
            issued_at_ms=issued_at_ms,
        )
        try:
            self._receipt_store.save(issued)
        except Exception:
            # Derived-data failure: the durable decision stands; the
            # receipt may be re-issued by operational recovery.
            pass

    def _publish_binding_rejection(
        self, record: InboxRecord, exc: TelemetryAdapterError, now: datetime
    ) -> None:
        """Best-effort C4 REJECT evidence for adapter-level rejections.

        Only possible when the envelope still parses (packet_id is a
        contract requirement). Uses the server-side expected zone/device
        — never packet-claimed values.
        """
        try:
            packet_id = parse_envelope(record.raw_envelope).packet_id
        except PacketFormatError:
            return
        event = EvidenceEvent(
            schema_version="1.0",
            event_id=f"C4-REJ:{record.staging_id}",
            component="C4",
            event_type="ASSESSMENT",
            occurred_at=now,
            zone_id=record.expected_zone,
            device_id=record.expected_device_id,
            packet_id=packet_id,
            correlation_id=record.correlation_id,
            source_origin=record.source_origin,
            payload={
                "mandatory_security_pass": False,
                "trust_label": "UNTRUSTED",
                "routing_outcome": "REJECT",
                "reason_codes": [
                    "DEVICE_ZONE_BINDING_MISMATCH",
                    type(exc).__name__,
                ],
                "security_event_category": "PRE_ASSESSMENT_REJECTION",
                "error_detail": str(exc)[:300],
            },
        )
        with session_scope(self._session_factory) as session:
            if self._publisher is not None:
                self._publisher(event, None, session)
            else:
                from apps.observability.write import append_evidence
                append_evidence(session, event)


class _PreAssessmentError(Exception):
    """Internal wrapper: parse/adapter failures are permanent, not
    transient — they must not be retried."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.cause = cause
