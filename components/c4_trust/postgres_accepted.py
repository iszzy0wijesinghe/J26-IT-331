"""Transaction-bound accepted telemetry storage for Component C1."""

from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.accepted_telemetry import (
    AcceptedTelemetryError,
    AcceptedTelemetryRecord,
    record_from_assessment,
)
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import SourceOrigin


class PostgresAcceptedTelemetryStore:
    """Accepted telemetry store using the caller's SQLAlchemy transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _to_record(row) -> AcceptedTelemetryRecord:
        return AcceptedTelemetryRecord(
            observation_id=row["observation_id"],
            packet_id=row["packet_id"],
            device_id=row["device_id"],
            zone_id=row["zone_id"],
            received_at=row["received_at"],
            telemetry_data=row["telemetry_data"],
            c4_assessment_id=row["c4_assessment_id"],
            c4_outcome=row["c4_outcome"],
            source_origin=SourceOrigin(row["source_origin"]),
            created_at=row["created_at"],
        )

    def insert(self, record: AcceptedTelemetryRecord) -> bool:
        if record.c4_outcome != "ACCEPT":
            raise AcceptedTelemetryError("Only ACCEPT records are allowed")

        inserted = self._session.execute(
            text("""
                INSERT INTO c4_accepted_telemetry (
                    observation_id, packet_id, device_id, zone_id,
                    received_at, telemetry_data, c4_assessment_id,
                    c4_outcome, source_origin, created_at
                ) VALUES (
                    :observation_id, :packet_id, :device_id, :zone_id,
                    :received_at, CAST(:telemetry_data AS JSONB),
                    :c4_assessment_id, :c4_outcome, :source_origin,
                    :created_at
                )
                ON CONFLICT (packet_id) DO NOTHING
                RETURNING packet_id
            """),
            {
                "observation_id": record.observation_id,
                "packet_id": record.packet_id,
                "device_id": record.device_id,
                "zone_id": record.zone_id,
                "received_at": record.received_at,
                "telemetry_data": json.dumps(
                    record.telemetry_data,
                    allow_nan=False,
                ),
                "c4_assessment_id": record.c4_assessment_id,
                "c4_outcome": record.c4_outcome,
                "source_origin": record.source_origin.value,
                "created_at": record.created_at,
            },
        ).scalar_one_or_none()

        if inserted is not None:
            return True

        existing = self.get_by_packet_id(record.packet_id)

        if existing is None:
            raise AcceptedTelemetryError("Existing packet could not be read")

        if (
            existing.device_id != record.device_id
            or existing.zone_id != record.zone_id
            or existing.source_origin != record.source_origin
            or existing.telemetry_data != record.telemetry_data
            or existing.c4_outcome != record.c4_outcome
        ):
            raise AcceptedTelemetryError("Accepted packet content conflict")

        return False

    def get_by_packet_id(
        self,
        packet_id: str,
    ) -> AcceptedTelemetryRecord | None:
        row = self._session.execute(
            text("""
                SELECT *
                FROM c4_accepted_telemetry
                WHERE packet_id = :packet_id
            """),
            {"packet_id": packet_id},
        ).mappings().one_or_none()

        return self._to_record(row) if row is not None else None

    def list_records(
        self,
        *,
        zone_id: str | None = None,
        source_origin: SourceOrigin | None = None,
        limit: int = 500,
    ) -> list[AcceptedTelemetryRecord]:
        if not 1 <= limit <= 10000:
            raise ValueError("Invalid record limit")

        conditions = ["c4_outcome = 'ACCEPT'"]
        params = {"limit": limit}

        if zone_id is not None:
            conditions.append("zone_id = :zone_id")
            params["zone_id"] = zone_id

        if source_origin is not None:
            conditions.append("source_origin = :source_origin")
            params["source_origin"] = source_origin.value

        query = (
            "SELECT * FROM c4_accepted_telemetry WHERE "
            + " AND ".join(conditions)
            + " ORDER BY received_at, packet_id LIMIT :limit"
        )

        rows = self._session.execute(
            text(query),
            params,
        ).mappings().all()

        return [self._to_record(row) for row in rows]

    def count(self) -> int:
        return self._session.execute(
            text("SELECT COUNT(*) FROM c4_accepted_telemetry")
        ).scalar_one()


class PostgresAcceptedTelemetrySink:
    """Deliver accepted telemetry using the same transaction as C4 evidence."""

    def accept(
        self,
        packet: TelemetryPacket,
        assessment: C4TrustAssessment,
        session: Session | None = None,
    ) -> bool:
        if session is None:
            raise AcceptedTelemetryError("Database session required")

        record = record_from_assessment(packet, assessment)

        return PostgresAcceptedTelemetryStore(session).insert(record)
