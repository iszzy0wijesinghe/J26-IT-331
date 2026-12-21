"""Transaction-bound C4 PostgreSQL ingestion capacity guard."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.inbox import InboxRecord


class InboxCapacityError(Exception):
    """Inbox admission capacity has been exceeded."""


class InboxAdmissionBusy(Exception):
    """Another guarded ingestion transaction is active."""


@dataclass(frozen=True)
class InboxCapacityPolicy:
    max_active_per_binding: int = 120
    max_active_total: int = 1200
    max_stored_total: int = 10000

    def __post_init__(self) -> None:
        values = (
            self.max_active_per_binding,
            self.max_active_total,
            self.max_stored_total,
        )

        if any(type(value) is not int for value in values):
            raise ValueError("Capacity limits must be integers")

        if not (
            1 <= self.max_active_per_binding
            <= self.max_active_total
            <= self.max_stored_total
            <= 100_000
        ):
            raise ValueError("Invalid inbox capacity limits")


class PostgresInboxCapacityGuard:
    """Guard cooperating writers in the same PostgreSQL transaction."""

    def __init__(
        self,
        policy: InboxCapacityPolicy | None = None,
    ) -> None:
        self.policy = policy or InboxCapacityPolicy()

    def ensure_available(
        self,
        session: Session,
        record: InboxRecord,
    ) -> None:

        if not session.in_transaction():
            raise RuntimeError(
                "Caller-owned transaction required"
            )

        isolation = session.execute(
            text("SHOW transaction_isolation")
        ).scalar_one()

        if isolation != "read committed":
            raise RuntimeError(
                "Capacity guard requires READ COMMITTED"
            )

        locked = session.execute(
            text("""
                SELECT pg_try_advisory_xact_lock(
                    CAST(431171 AS bigint) * 4294967296
                    + CAST(
                        CAST(
                            CAST(
                                'c4_ingest_inbox' AS regclass
                            ) AS oid
                        ) AS bigint
                    )
                )
            """)
        ).scalar_one()

        if not locked:
            raise InboxAdmissionBusy(
                "Inbox admission temporarily busy"
            )

        counts = session.execute(
            text("""
                SELECT
                    COUNT(*) AS stored_total,

                    COUNT(*) FILTER (
                        WHERE status IN (
                            'PENDING', 'PROCESSING'
                        )
                    ) AS active_total,

                    COUNT(*) FILTER (
                        WHERE status IN (
                            'PENDING', 'PROCESSING'
                        )
                        AND expected_device_id = :device_id
                        AND expected_zone = :zone_id
                        AND source_origin = :source_origin
                    ) AS active_binding

                FROM c4_ingest_inbox
            """),
            {
                "device_id": record.expected_device_id,
                "zone_id": record.expected_zone,
                "source_origin": record.source_origin.value,
            },
        ).mappings().one()

        if counts["stored_total"] >= self.policy.max_stored_total:
            raise InboxCapacityError(
                "Inbox storage capacity exceeded"
            )

        if counts["active_total"] >= self.policy.max_active_total:
            raise InboxCapacityError(
                "Total active inbox capacity exceeded"
            )

        if (
            counts["active_binding"]
            >= self.policy.max_active_per_binding
        ):
            raise InboxCapacityError(
                "Device binding inbox capacity exceeded"
            )
