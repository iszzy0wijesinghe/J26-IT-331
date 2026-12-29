"""Transactional C4-to-C1 accepted telemetry consumption."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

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


@dataclass(frozen=True)
class C1DeliveryDeferral:
    """One row of ``c4_c1_delivery_deferrals`` (operator visibility)."""

    observation_id: str
    attempts: int
    deferred_until: datetime | None
    last_error: str | None
    status: str  # "DEFERRED" | "DEAD_LETTER"
    created_at: datetime
    updated_at: datetime


C1Processor = Callable[[Session, C1HandoffItem], str]


class PostgresC1HandoffWorker:
    """Consume accepted telemetry in a single C1 transaction.

    The processing callback must use the supplied session.
    It must not commit or execute irreversible external actions.

    Failure handling
    ----------------
    A processor failure rolls back only the savepoint-scoped delivery
    work; the worker then records a row in
    ``c4_c1_delivery_deferrals`` and continues with the next eligible
    packet instead of letting one bad packet block the queue. Deferred
    packets become eligible again when ``deferred_until`` passes. After
    ``max_attempts`` failures the packet is moved to ``DEAD_LETTER``
    for operator review; the accepted telemetry row is preserved.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        processor: C1Processor,
        *,
        source_origin: SourceOrigin,
        max_attempts: int = 5,
        base_backoff_seconds: float = 30.0,
        backoff_multiplier: float = 2.0,
        max_backoff_seconds: float = 3600.0,
        max_candidates_per_call: int = 100,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(source_origin, SourceOrigin):
            raise ValueError("An explicit source origin is required")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if base_backoff_seconds < 0:
            raise ValueError("base_backoff_seconds must be >= 0")
        if backoff_multiplier < 1:
            raise ValueError("backoff_multiplier must be >= 1")
        if max_backoff_seconds < base_backoff_seconds:
            raise ValueError(
                "max_backoff_seconds must be >= base_backoff_seconds"
            )
        if max_candidates_per_call < 1:
            raise ValueError("max_candidates_per_call must be at least 1")

        self._session_factory = session_factory
        self._processor = processor
        self._source_origin = source_origin
        self._max_attempts = max_attempts
        self._base_backoff_seconds = base_backoff_seconds
        self._backoff_multiplier = backoff_multiplier
        self._max_backoff_seconds = max_backoff_seconds
        self._max_candidates_per_call = max_candidates_per_call
        self._clock = clock or (lambda: datetime.now(UTC))

    def process_next(self) -> C1DeliveryReceipt | None:
        """Deliver at most one packet; failures are deferred, not raised.

        Returns the delivery receipt on success, ``None`` when no
        eligible packet remains or every examined candidate was
        deferred during this call. Deferral rows are committed in the
        same transaction even when nothing was delivered.
        """
        with self._session_factory() as session:
            with session.begin():
                return self._consume(session)

    def requeue(self, observation_id: str) -> bool:
        """Return a DEAD_LETTER observation to the delivery queue.

        Operator action after the underlying C1-side cause is fixed.
        Resets the attempt counter and makes the packet immediately
        eligible. Returns True when a dead-lettered row was requeued.
        """
        with self._session_factory() as session:
            with session.begin():
                updated = session.execute(
                    text("""
                        UPDATE c4_c1_delivery_deferrals
                        SET status = 'DEFERRED',
                            attempts = 0,
                            deferred_until = :now,
                            last_error = NULL,
                            updated_at = :now
                        WHERE observation_id = :observation_id
                          AND status = 'DEAD_LETTER'
                    """),
                    {
                        "observation_id": observation_id,
                        "now": self._clock(),
                    },
                )
                return updated.rowcount == 1

    def list_deferrals(
        self,
        *,
        status: str | None = None,
        limit: int = 500,
    ) -> list[C1DeliveryDeferral]:
        """Read deferral rows for operator review."""
        if not 1 <= limit <= 10000:
            raise ValueError("Invalid deferral limit")

        query = """
            SELECT observation_id, attempts, deferred_until,
                   last_error, status, created_at, updated_at
            FROM c4_c1_delivery_deferrals
        """
        params: dict[str, object] = {"limit": limit}

        if status is not None:
            query += " WHERE status = :status"
            params["status"] = status

        query += " ORDER BY updated_at DESC, observation_id LIMIT :limit"

        with self._session_factory() as session:
            rows = session.execute(
                text(query), params
            ).mappings().all()

        return [
            C1DeliveryDeferral(
                observation_id=row["observation_id"],
                attempts=row["attempts"],
                deferred_until=row["deferred_until"],
                last_error=row["last_error"],
                status=row["status"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    def _consume(
        self,
        session: Session,
    ) -> C1DeliveryReceipt | None:
        examined = 0

        while examined < self._max_candidates_per_call:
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
                      AND NOT EXISTS (
                          SELECT 1
                          FROM c4_c1_delivery_deferrals AS d
                          WHERE d.observation_id = a.observation_id
                            AND (
                                d.status = 'DEAD_LETTER'
                                OR (
                                    d.status = 'DEFERRED'
                                    AND d.deferred_until > :now
                                )
                            )
                      )
                    ORDER BY a.received_at, a.packet_id
                    LIMIT 1
                    FOR UPDATE OF a SKIP LOCKED
                """),
                {
                    "source_origin": self._source_origin.value,
                    "now": self._clock(),
                },
            ).mappings().one_or_none()

            if candidate is None:
                return None

            examined += 1

            # Recheck under the row lock: the packet may have been
            # acknowledged or deferred by a committed concurrent worker
            # between candidate selection and lock acquisition.
            blocked = session.execute(
                text("""
                    SELECT
                        EXISTS (
                            SELECT 1
                            FROM c4_c1_delivery_receipts
                            WHERE observation_id = :observation_id
                        ) AS receipted,
                        EXISTS (
                            SELECT 1
                            FROM c4_c1_delivery_deferrals AS d
                            WHERE d.observation_id = :observation_id
                              AND (
                                  d.status = 'DEAD_LETTER'
                                  OR (
                                      d.status = 'DEFERRED'
                                      AND d.deferred_until > :now
                                  )
                              )
                        ) AS deferred
                """),
                {
                    "observation_id": candidate["observation_id"],
                    "now": self._clock(),
                },
            ).mappings().one()

            if blocked["receipted"] or blocked["deferred"]:
                continue

            receipt = self._try_deliver(session, candidate)

            if receipt is not None:
                return receipt

        return None

    def _try_deliver(
        self,
        session: Session,
        candidate,
    ) -> C1DeliveryReceipt | None:
        """Attempt one delivery inside a savepoint.

        The savepoint isolates the C1 processor's writes and the
        receipt insert: on any failure everything inside is rolled
        back while the outer transaction stays usable, so the deferral
        record below is always persisted.
        """
        observation_id = candidate["observation_id"]
        acknowledged_at: datetime | None = None

        try:
            with session.begin_nested():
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
                    raise ValueError(
                        "C1 processing reference is required"
                    )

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
        except Exception as exc:
            self._record_deferral(
                session, observation_id, exc
            )
            return None

        return C1DeliveryReceipt(
            observation_id=observation_id,
            packet_id=candidate["packet_id"],
            c4_assessment_id=record.c4_assessment_id,
            processing_reference=reference,
            acknowledged_at=acknowledged_at,
        )

    def _backoff_seconds(self, attempts: int) -> float:
        delay = self._base_backoff_seconds * (
            self._backoff_multiplier ** (attempts - 1)
        )
        return min(delay, self._max_backoff_seconds)

    def _record_deferral(
        self,
        session: Session,
        observation_id: str,
        error: Exception,
    ) -> None:
        """Upsert the deferral row inside the outer transaction.

        Runs after the delivery savepoint has been rolled back, so
        C1-side partial writes are already gone while this record
        commits with the rest of the call.
        """
        now = self._clock()

        existing = session.execute(
            text("""
                SELECT attempts
                FROM c4_c1_delivery_deferrals
                WHERE observation_id = :observation_id
            """),
            {"observation_id": observation_id},
        ).mappings().one_or_none()

        attempts = (existing["attempts"] if existing else 0) + 1
        dead_letter = attempts >= self._max_attempts
        status = "DEAD_LETTER" if dead_letter else "DEFERRED"
        deferred_until = (
            None
            if dead_letter
            else now + timedelta(seconds=self._backoff_seconds(attempts))
        )
        last_error = f"{type(error).__name__}: {error}"[:2000]

        if existing is None:
            session.execute(
                text("""
                    INSERT INTO c4_c1_delivery_deferrals (
                        observation_id,
                        attempts,
                        deferred_until,
                        last_error,
                        status,
                        created_at,
                        updated_at
                    )
                    VALUES (
                        :observation_id,
                        :attempts,
                        :deferred_until,
                        :last_error,
                        :status,
                        :now,
                        :now
                    )
                """),
                {
                    "observation_id": observation_id,
                    "attempts": attempts,
                    "deferred_until": deferred_until,
                    "last_error": last_error,
                    "status": status,
                    "now": now,
                },
            )
        else:
            session.execute(
                text("""
                    UPDATE c4_c1_delivery_deferrals
                    SET attempts = :attempts,
                        deferred_until = :deferred_until,
                        last_error = :last_error,
                        status = :status,
                        updated_at = :now
                    WHERE observation_id = :observation_id
                """),
                {
                    "observation_id": observation_id,
                    "attempts": attempts,
                    "deferred_until": deferred_until,
                    "last_error": last_error,
                    "status": status,
                    "now": now,
                },
            )
