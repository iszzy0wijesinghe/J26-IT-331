"""Transactional C4-to-C1 accepted telemetry consumption."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.accepted_telemetry import AcceptedTelemetryError
from components.c4_trust.postgres_accepted import PostgresAcceptedTelemetryStore
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import SourceOrigin


@dataclass(frozen=True)
class C1HandoffItem:
    observation_id: str
    c4_assessment_id: str
    packet: TelemetryPacket


@dataclass(frozen=True)
class C1DeliveryReceipt:
    observation_id: str
    packet_id: str
    c4_assessment_id: str
    processing_reference: str
    acknowledged_at: datetime


C1Processor = Callable[[Session, C1HandoffItem], str]


class PostgresC1HandoffWorker:
    """Consume accepted telemetry in a single C1 transaction.

    The processing callback must use the supplied session.
    It must not commit or execute irreversible external actions.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        processor: C1Processor,
        *,
        source_origin: SourceOrigin,
    ) -> None:
        if not isinstance(source_origin, SourceOrigin):
            raise ValueError("An explicit source origin is required")

        self._session_factory = session_factory
        self._processor = processor
        self._source_origin = source_origin

    def process_next(self) -> C1DeliveryReceipt | None:
        with self._session_factory() as session:
            with session.begin():
                return self._consume(session)

    def _consume(
        self,
        session: Session,
    ) -> C1DeliveryReceipt | None:

        while True:
            candidate = session.execute(
                text("""
                    SELECT a.packet_id, a.observation_id
                    FROM c4_accepted_telemetry AS a
                    WHERE a.c4_outcome = 'ACCEPT'
                      AND a.source_origin = :source_origin
                      AND NOT EXISTS (
                          SELECT 1
                          FROM c4_c1_delivery_receipts AS r
                          WHERE r.observation_id = a.observation_id
                      )
                    ORDER BY a.received_at, a.packet_id
                    LIMIT 1
                    FOR UPDATE OF a SKIP LOCKED
                """),
                {"source_origin": self._source_origin.value},
            ).mappings().one_or_none()

            if candidate is None:
                return None

            # Recheck after acquiring the accepted observation lock.
            existing = session.execute(
                text("""
                    SELECT observation_id
                    FROM c4_c1_delivery_receipts
                    WHERE observation_id = :observation_id
                """),
                {
                    "observation_id": candidate["observation_id"],
                },
            ).scalar_one_or_none()

            if existing is None:
                break

        record = PostgresAcceptedTelemetryStore(
            session
        ).get_by_packet_id(candidate["packet_id"])

        if record is None or record.c4_outcome != "ACCEPT":
            raise AcceptedTelemetryError(
                "Invalid accepted telemetry handoff"
            )

        data = record.telemetry_data

        packet = TelemetryPacket.model_validate({
            "schema_version": "1.0",
            "packet_id": record.packet_id,
            "device_id": record.device_id,
            "zone_id": record.zone_id,
            "received_at": record.received_at,
            "observed_at": data["observed_at"],
            "boot_id": data["boot_id"],
            "sequence_no": data["sequence_no"],
            "measurements": data["measurements"],
            "device_health": data["device_health"],
            "source_origin": record.source_origin,
            "correlation_id": data.get("correlation_id"),
            "test_run_id": data.get("test_run_id"),
        })

        item = C1HandoffItem(
            observation_id=record.observation_id,
            c4_assessment_id=record.c4_assessment_id,
            packet=packet,
        )

        reference = self._processor(session, item)

        if not isinstance(reference, str) or not reference.strip():
            raise ValueError("C1 processing reference is required")

        acknowledged_at = session.execute(
            text("""
                INSERT INTO c4_c1_delivery_receipts (
                    observation_id,
                    c4_assessment_id,
                    processing_reference
                )
                VALUES (
                    :observation_id,
                    :c4_assessment_id,
                    :processing_reference
                )
                RETURNING acknowledged_at
            """),
            {
                "observation_id": record.observation_id,
                "c4_assessment_id": record.c4_assessment_id,
                "processing_reference": reference,
            },
        ).scalar_one()

        return C1DeliveryReceipt(
            observation_id=record.observation_id,
            packet_id=record.packet_id,
            c4_assessment_id=record.c4_assessment_id,
            processing_reference=reference,
            acknowledged_at=acknowledged_at,
        )
