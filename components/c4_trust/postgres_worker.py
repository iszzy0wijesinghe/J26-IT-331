"""Transaction-bound PostgreSQL C4 inbox worker."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from apps.observability.write import append_evidence
from components.c4_trust.inbox import InboxError, InboxRecord, InboxStatus
from components.c4_trust.packet_envelope import (
    PacketFormatError,
    parse_envelope,
)
from components.c4_trust.postgres_inbox import PostgresInboxStore
from components.c4_trust.telemetry_adapter import TelemetryAdapterError
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.evidence import EvidenceEvent
from shared.enums import C4RoutingOutcome, SourceOrigin

ROUTING_STATUS = {
    C4RoutingOutcome.ACCEPT: InboxStatus.ACCEPTED,
    C4RoutingOutcome.QUARANTINE: InboxStatus.QUARANTINED,
    C4RoutingOutcome.REJECT: InboxStatus.REJECTED,
}

PacketProcessor = Callable[
    [Session, InboxRecord],
    C4TrustAssessment,
]

RejectionPublisher = Callable[
    [Session, InboxRecord, datetime],
    None,
]


@dataclass(frozen=True)
class InboxProcessingResult:
    staging_id: str
    status: InboxStatus
    assessment: C4TrustAssessment | None = None
    error_code: str | None = None


def publish_adapter_rejection(
    session: Session,
    record: InboxRecord,
    now: datetime,
) -> None:
    packet = parse_envelope(record.raw_envelope)

    event_hash = hashlib.sha256(
        record.staging_id.encode("utf-8")
    ).hexdigest()

    event = EvidenceEvent(
        schema_version="1.0",
        event_id=f"C4-REJ:{event_hash}",
        component="C4",
        event_type="ASSESSMENT",
        occurred_at=now,
        zone_id=record.expected_zone,
        device_id=None,
        packet_id=packet.packet_id,
        correlation_id=record.correlation_id,
        source_origin=record.source_origin,
        payload={
            "mandatory_security_pass": False,
            "trust_label": "UNTRUSTED",
            "routing_outcome": "REJECT",
            "reason_codes": ["TELEMETRY_ADAPTER_ERROR"],
            "expected_device_id": record.expected_device_id,
            "packet_identity_verified": False,
            "packet_id_is_synthetic": False,
            "staging_id": record.staging_id,
            "security_event_category": "PRE_ASSESSMENT_REJECTION",
        },
    )

    append_evidence(session, event)


def publish_malformed_rejection(
    session: Session,
    record: InboxRecord,
    now: datetime,
) -> None:
    """Audit malformed input without trusting its claimed identity."""

    event_hash = hashlib.sha256(
        record.staging_id.encode("utf-8")
    ).hexdigest()

    event = EvidenceEvent(
        schema_version="1.0",
        event_id=f"C4-MAL:{event_hash}",
        component="C4",
        event_type="ASSESSMENT",
        occurred_at=now,
        zone_id=record.expected_zone,
        device_id=None,
        packet_id=f"unparsed:{event_hash}",
        correlation_id=record.correlation_id,
        source_origin=record.source_origin,
        payload={
            "mandatory_security_pass": False,
            "trust_label": "UNTRUSTED",
            "routing_outcome": "REJECT",
            "reason_codes": ["MALFORMED_ENVELOPE"],
            "security_event_category": "PRE_ASSESSMENT_REJECTION",
            "expected_device_id": record.expected_device_id,
            "packet_identity_verified": False,
            "packet_id_is_synthetic": True,
            "staging_id": record.staging_id,
        },
    )

    append_evidence(session, event)


class PostgresInboxWorker:
    """Process one staged packet per database transaction.

    Processors must use the supplied session and must not commit
    independently or perform irreversible external side effects.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        processor: PacketProcessor,
        *,
        worker_id: str,
        source_origin: SourceOrigin | None = None,
        rejection_publisher: RejectionPublisher = publish_adapter_rejection,
        malformed_publisher: RejectionPublisher = publish_malformed_rejection,
    ) -> None:
        if not worker_id:
            raise ValueError("Worker ID is required")

        self._session_factory = session_factory
        self._processor = processor
        if source_origin is not None and not isinstance(
            source_origin, SourceOrigin
        ):
            raise ValueError("Invalid worker source origin")

        self._source_origin = source_origin
        self._worker_id = worker_id
        self._rejection_publisher = rejection_publisher
        self._malformed_publisher = malformed_publisher

    def process_next(
        self,
        now: datetime | None = None,
    ) -> InboxProcessingResult | None:
        claimed_at = now or datetime.now(UTC)

        with self._session_factory() as session:
            with session.begin():
                store = PostgresInboxStore(session)

                record = store.claim_next(
                    self._worker_id,
                    claimed_at,
                    source_origin=self._source_origin,
                )

                if record is None:
                    return None

                finished_at = now or datetime.now(UTC)

                try:
                    # All processing effects are protected by a savepoint.
                    with session.begin_nested():
                        assessment = self._processor(session, record)

                        status = ROUTING_STATUS.get(
                            assessment.routing_outcome
                        )

                        if status is None:
                            raise InboxError("Invalid C4 routing outcome")

                        finished_at = now or datetime.now(UTC)

                        store.complete(
                            record.staging_id,
                            self._worker_id,
                            status=status,
                            now=finished_at,
                            packet_id=assessment.packet_id,
                            device_id=assessment.device_id,
                            zone_id=record.expected_zone,
                            assessment_id=assessment.assessment_id,
                            routing_outcome=assessment.routing_outcome.value,
                        )

                    return InboxProcessingResult(
                        record.staging_id,
                        status,
                        assessment,
                    )

                except PacketFormatError:
                    finished_at = now or datetime.now(UTC)

                    try:
                        with session.begin_nested():
                            self._malformed_publisher(
                                session,
                                record,
                                finished_at,
                            )

                            store.complete(
                                record.staging_id,
                                self._worker_id,
                                status=InboxStatus.FAILED,
                                now=finished_at,
                                error_code="MALFORMED_ENVELOPE",
                                error_detail="Packet could not be parsed",
                            )

                        return InboxProcessingResult(
                            record.staging_id,
                            InboxStatus.FAILED,
                            error_code="MALFORMED_ENVELOPE",
                        )

                    except Exception:
                        return self._retry(
                            store, record, finished_at
                        )

                except TelemetryAdapterError:
                    try:
                        with session.begin_nested():
                            self._rejection_publisher(
                                session,
                                record,
                                finished_at,
                            )

                            store.complete(
                                record.staging_id,
                                self._worker_id,
                                status=InboxStatus.REJECTED,
                                now=finished_at,
                                routing_outcome="REJECT",
                                error_code="TELEMETRY_ADAPTER_ERROR",
                            )

                        return InboxProcessingResult(
                            record.staging_id,
                            InboxStatus.REJECTED,
                            error_code="TELEMETRY_ADAPTER_ERROR",
                        )

                    except Exception:
                        return self._retry(
                            store, record, finished_at
                        )

                except Exception:
                    return self._retry(
                        store, record, finished_at
                    )

    def _retry(
        self,
        store: PostgresInboxStore,
        record: InboxRecord,
        now: datetime,
    ) -> InboxProcessingResult:
        store.requeue(
            record.staging_id,
            self._worker_id,
            now,
        )

        updated = store.get(record.staging_id)

        if updated is None:
            raise InboxError("Inbox record unavailable after retry")

        return InboxProcessingResult(
            record.staging_id,
            updated.status,
            error_code=(
                "INBOX_RETRY_EXHAUSTED"
                if updated.status is InboxStatus.FAILED
                else "PROCESSING_RETRY"
            ),
        )

    def recover(
        self,
        lease_seconds: float = 60.0,
        now: datetime | None = None,
    ) -> int:
        with self._session_factory() as session:
            with session.begin():
                return PostgresInboxStore(session).recover_expired(
                    now or datetime.now(UTC),
                    lease_seconds,
                    source_origin=self._source_origin,
                )
