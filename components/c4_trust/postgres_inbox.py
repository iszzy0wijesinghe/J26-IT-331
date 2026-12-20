"""Transaction-bound PostgreSQL telemetry inbox."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.inbox import (
    TERMINAL_STATUSES,
    ClaimConflictError,
    InboxError,
    InboxRecord,
    InboxStatus,
)
from shared.enums import SourceOrigin


class PostgresInboxStore:
    """PostgreSQL inbox with caller-owned transaction boundaries."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _record(row) -> InboxRecord:
        values = dict(row)
        values["raw_envelope"] = bytes(values["raw_envelope"])
        return InboxRecord.from_dict(values)

    def enqueue(self, record: InboxRecord) -> bool:
        if (
            record.status is not InboxStatus.PENDING
            or record.attempts != 0
            or record.claimed_by is not None
            or record.claimed_at is not None
            or record.processed_at is not None
            or record.max_attempts < 1
        ):
            raise InboxError("Only fresh pending records can be enqueued")

        if (
            not record.staging_id
            or not record.expected_device_id
            or not record.expected_zone
            or not isinstance(record.raw_envelope, bytes)
            or record.received_at.utcoffset() is None
            or record.created_at.utcoffset() is None
        ):
            raise InboxError("Invalid inbox record")

        inserted = self._session.execute(
            text("""
                INSERT INTO c4_ingest_inbox (
                    staging_id, raw_envelope, received_at,
                    expected_device_id, expected_zone,
                    source_origin, correlation_id,
                    status, attempts, max_attempts, created_at
                )
                VALUES (
                    :staging_id, :raw_envelope, :received_at,
                    :expected_device_id, :expected_zone,
                    :source_origin, :correlation_id,
                    'PENDING', 0, :max_attempts, :created_at
                )
                ON CONFLICT (staging_id) DO NOTHING
                RETURNING staging_id
            """),
            {
                "staging_id": record.staging_id,
                "raw_envelope": record.raw_envelope,
                "received_at": record.received_at,
                "expected_device_id": record.expected_device_id,
                "expected_zone": record.expected_zone,
                "source_origin": record.source_origin.value,
                "correlation_id": record.correlation_id,
                "max_attempts": record.max_attempts,
                "created_at": record.created_at,
            },
        ).scalar_one_or_none()

        if inserted is not None:
            return True

        existing = self.get(record.staging_id)

        if existing is None:
            raise InboxError("Existing inbox record unavailable")

        if (
            existing.raw_envelope != record.raw_envelope
            or existing.expected_device_id != record.expected_device_id
            or existing.expected_zone != record.expected_zone
            or existing.source_origin != record.source_origin
            or existing.received_at != record.received_at
            or existing.correlation_id != record.correlation_id
            or existing.max_attempts != record.max_attempts
        ):
            raise InboxError("Staging ID content conflict")

        return False

    def claim_next(
        self,
        worker_id: str,
        now: datetime,
        *,
        source_origin: SourceOrigin | None = None,
    ) -> InboxRecord | None:
        if source_origin is not None and not isinstance(
            source_origin, SourceOrigin
        ):
            raise InboxError("Invalid source origin")

        if not worker_id or now.utcoffset() is None:
            raise InboxError("Invalid worker or claim timestamp")

        row = self._session.execute(
            text("""
                WITH candidate AS (
                    SELECT queued.staging_id
                    FROM c4_ingest_inbox AS queued
                    WHERE queued.status = 'PENDING'
                      AND queued.attempts < queued.max_attempts
                      AND (
                          CAST(:source_origin AS TEXT) IS NULL
                          OR queued.source_origin = :source_origin
                      )
                      AND NOT EXISTS (
                          SELECT 1
                          FROM c4_ingest_inbox AS earlier
                          WHERE earlier.expected_device_id =
                                queued.expected_device_id
                            AND (
                                earlier.status = 'PROCESSING'
                                OR (
                                    earlier.status = 'PENDING'
                                    AND (
                                        earlier.received_at,
                                        earlier.created_at,
                                        earlier.staging_id
                                    ) < (
                                        queued.received_at,
                                        queued.created_at,
                                        queued.staging_id
                                    )
                                )
                            )
                      )
                    ORDER BY queued.received_at,
                             queued.created_at,
                             queued.staging_id
                    LIMIT 1
                    FOR UPDATE OF queued SKIP LOCKED
                )
                UPDATE c4_ingest_inbox AS inbox
                SET status = 'PROCESSING',
                    claimed_by = :worker_id,
                    claimed_at = :now,
                    attempts = inbox.attempts + 1
                FROM candidate
                WHERE inbox.staging_id = candidate.staging_id
                RETURNING inbox.*
            """),
            {
                "worker_id": worker_id,
                "now": now,
                "source_origin": (
                    source_origin.value
                    if source_origin is not None else None
                ),
            },
        ).mappings().one_or_none()

        return self._record(row) if row is not None else None

    def _require_claim(
        self,
        staging_id: str,
        worker_id: str,
    ) -> InboxRecord:
        row = self._session.execute(
            text("""
                SELECT *
                FROM c4_ingest_inbox
                WHERE staging_id = :staging_id
                  AND status = 'PROCESSING'
                  AND claimed_by = :worker_id
                FOR UPDATE
            """),
            {
                "staging_id": staging_id,
                "worker_id": worker_id,
            },
        ).mappings().one_or_none()

        if row is None:
            raise ClaimConflictError(
                f"Inbox record not owned by worker: {staging_id}"
            )

        return self._record(row)

    def complete(
        self,
        staging_id: str,
        worker_id: str,
        *,
        status: InboxStatus,
        now: datetime,
        packet_id: str | None = None,
        device_id: str | None = None,
        zone_id: str | None = None,
        assessment_id: str | None = None,
        routing_outcome: str | None = None,
        error_code: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        record = self._require_claim(staging_id, worker_id)

        if status not in TERMINAL_STATUSES:
            raise InboxError("Invalid terminal inbox status")

        if status is InboxStatus.ACCEPTED:
            if (
                routing_outcome != "ACCEPT"
                or not packet_id
                or not assessment_id
                or device_id != record.expected_device_id
                or zone_id != record.expected_zone
            ):
                raise InboxError("Accepted inbox identity or assessment mismatch")

        if (
            status is InboxStatus.QUARANTINED
            and routing_outcome != "QUARANTINE"
        ):
            raise InboxError("Invalid quarantine routing outcome")

        if status is not InboxStatus.ACCEPTED and routing_outcome == "ACCEPT":
            raise InboxError("Non-accepted status cannot have ACCEPT outcome")

        self._session.execute(
            text("""
                UPDATE c4_ingest_inbox
                SET status = :status,
                    packet_id = :packet_id,
                    device_id = :device_id,
                    zone_id = :zone_id,
                    assessment_id = :assessment_id,
                    routing_outcome = :routing_outcome,
                    error_code = :error_code,
                    error_detail = :error_detail,
                    processed_at = :now
                WHERE staging_id = :staging_id
            """),
            {
                "staging_id": staging_id,
                "status": status.value,
                "packet_id": packet_id,
                "device_id": device_id,
                "zone_id": zone_id,
                "assessment_id": assessment_id,
                "routing_outcome": routing_outcome,
                "error_code": error_code,
                "error_detail": error_detail,
                "now": now,
            },
        )

    def requeue(
        self,
        staging_id: str,
        worker_id: str,
        now: datetime,
    ) -> None:
        record = self._require_claim(staging_id, worker_id)
        exhausted = record.attempts >= record.max_attempts

        self._session.execute(
            text("""
                UPDATE c4_ingest_inbox
                SET status = :status,
                    claimed_by = NULL,
                    claimed_at = NULL,
                    processed_at = :processed_at,
                    error_code = :error_code
                WHERE staging_id = :staging_id
            """),
            {
                "staging_id": staging_id,
                "status": "FAILED" if exhausted else "PENDING",
                "processed_at": now if exhausted else None,
                "error_code": "INBOX_RETRY_EXHAUSTED" if exhausted else None,
            },
        )

    def recover_expired(
        self,
        now: datetime,
        lease_seconds: float,
        *,
        source_origin: SourceOrigin | None = None,
    ) -> int:
        if source_origin is not None and not isinstance(
            source_origin, SourceOrigin
        ):
            raise InboxError("Invalid source origin")

        if lease_seconds <= 0:
            raise InboxError("Lease duration must be positive")

        result = self._session.execute(
            text("""
                UPDATE c4_ingest_inbox
                SET status = CASE
                        WHEN attempts >= max_attempts THEN 'FAILED'
                        ELSE 'PENDING'
                    END,
                    processed_at = CASE
                        WHEN attempts >= max_attempts THEN :now
                        ELSE NULL
                    END,
                    error_code = CASE
                        WHEN attempts >= max_attempts
                        THEN 'INBOX_RETRY_EXHAUSTED'
                        ELSE NULL
                    END,
                    claimed_by = NULL,
                    claimed_at = NULL
                WHERE status = 'PROCESSING'
                  AND claimed_at < :cutoff
                  AND (
                      CAST(:source_origin AS TEXT) IS NULL
                      OR source_origin = :source_origin
                  )
            """),
            {
                "now": now,
                "cutoff": now - timedelta(seconds=lease_seconds),
                "source_origin": (
                    source_origin.value
                    if source_origin is not None else None
                ),
            },
        )

        return result.rowcount

    def get(self, staging_id: str) -> InboxRecord | None:
        row = self._session.execute(
            text("""
                SELECT *
                FROM c4_ingest_inbox
                WHERE staging_id = :staging_id
            """),
            {"staging_id": staging_id},
        ).mappings().one_or_none()

        return self._record(row) if row is not None else None

    def counts_by_status(self) -> dict[str, int]:
        rows = self._session.execute(
            text("""
                SELECT status, COUNT(*) AS n
                FROM c4_ingest_inbox
                GROUP BY status
            """)
        ).mappings().all()

        return {row["status"]: row["n"] for row in rows}
