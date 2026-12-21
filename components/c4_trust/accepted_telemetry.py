"""C4 accepted-telemetry handoff store — the ``c4_accepted_telemetry`` table.

Architecture::

    C4 gate + ML -> ACCEPT (non-duplicate)
      -> AcceptedTelemetrySink.accept(packet, assessment, session)
      -> c4_accepted_telemetry  (ONLY trusted telemetry lives here)
      -> Component C1 reads this table for credibility assessment

Guarantees
----------
- The sink re-verifies ``routing_outcome == ACCEPT``,
  ``mandatory_security_pass`` and the absence of
  ``DUPLICATE_RETRANSMISSION`` before inserting — defense in depth on
  top of the ingest pipeline's own routing.
- ``packet_id`` is UNIQUE: a repeated delivery is idempotent (insert
  returns False), never a second row.
- REJECT/QUARANTINE packets can never reach this store — the sink
  raises ``AcceptedTelemetryError`` if asked to store anything else.
- Raw rejected payloads are never stored here; only fully assessed
  ACCEPT telemetry (normalized fields, no signatures/keys).

Ownership note
--------------
The production table lives in TimescaleDB and its Alembic migration is
Core-owned (pending approval — see STAGED_INGEST_PROPOSAL.md). This
module provides the C4-owned port plus SQLite/in-memory reference
implementations so the full flow is testable today. The Postgres
implementation will insert through the SAME SQLAlchemy session as the
evidence write, making accepted-telemetry + evidence + replay state one
atomic transaction.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import (
    C4RoutingOutcome,
    C4TrustLabel,
    ProcessingStatus,
    SourceOrigin,
)


class AcceptedTelemetryError(Exception):
    """Raised when a non-ACCEPT packet is offered to the store."""


@dataclass
class AcceptedTelemetryRecord:
    """One row of ``c4_accepted_telemetry``."""

    observation_id: str
    packet_id: str
    device_id: str
    zone_id: str
    received_at: datetime
    telemetry_data: dict[str, Any]
    c4_assessment_id: str
    c4_outcome: str  # always "ACCEPT"
    source_origin: SourceOrigin
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_dict(self) -> dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "packet_id": self.packet_id,
            "device_id": self.device_id,
            "zone_id": self.zone_id,
            "received_at": self.received_at.isoformat(),
            "telemetry_data": self.telemetry_data,
            "c4_assessment_id": self.c4_assessment_id,
            "c4_outcome": self.c4_outcome,
            "source_origin": self.source_origin.value,
            "created_at": self.created_at.isoformat(),
        }


class AcceptedTelemetryStore(Protocol):
    """Port for the accepted-telemetry table."""

    def insert(self, record: AcceptedTelemetryRecord) -> bool:
        """Insert idempotently on packet_id. Returns True if a new row
        was written, False if packet_id already existed."""
        ...

    def get_by_packet_id(self, packet_id: str) -> AcceptedTelemetryRecord | None:
        ...

    def list_records(
        self,
        *,
        zone_id: str | None = None,
        source_origin: SourceOrigin | None = None,
        limit: int = 500,
    ) -> list[AcceptedTelemetryRecord]:
        """Read interface for Component C1 (and audit). C1 must consume
        ONLY records from this table — never the inbox."""
        ...

    def count(self) -> int:
        ...


def record_from_assessment(
    packet: TelemetryPacket, assessment: C4TrustAssessment
) -> AcceptedTelemetryRecord:
    """Build the accepted-telemetry row from a verified packet+assessment.

    Raises AcceptedTelemetryError unless the assessment is a genuine
    non-duplicate ACCEPT.
    """
    if assessment.routing_outcome is not C4RoutingOutcome.ACCEPT:
        raise AcceptedTelemetryError(
            f"refusing non-ACCEPT outcome {assessment.routing_outcome}"
        )
    if not assessment.mandatory_security_pass:
        raise AcceptedTelemetryError("mandatory security did not pass")
    if assessment.trust_label is not C4TrustLabel.TRUSTED:
        raise AcceptedTelemetryError(
            "accepted telemetry requires a TRUSTED assessment"
        )
    if (
        assessment.processing_status is ProcessingStatus.MODEL_UNAVAILABLE
        or "MODEL_UNAVAILABLE" in assessment.reason_codes
    ):
        raise AcceptedTelemetryError(
            "model-unavailable assessment cannot be accepted"
        )
    if "DUPLICATE_RETRANSMISSION" in assessment.reason_codes:
        raise AcceptedTelemetryError("duplicate retransmission suppressed")
    if (
        assessment.packet_id != packet.packet_id
        or assessment.device_id != packet.device_id
    ):
        raise AcceptedTelemetryError(
            "Assessment and packet identity mismatch"
        )

    telemetry_data = {
        "observed_at": packet.observed_at.isoformat(),
        "boot_id": packet.boot_id,
        "sequence_no": packet.sequence_no,
        "measurements": [m.model_dump(mode="json") for m in packet.measurements],
        "device_health": packet.device_health.model_dump(mode="json"),
    }
    if packet.correlation_id is not None:
        telemetry_data["correlation_id"] = packet.correlation_id

    if packet.test_run_id is not None:
        telemetry_data["test_run_id"] = packet.test_run_id

    return AcceptedTelemetryRecord(
        observation_id=f"c4acc-{uuid.uuid4().hex[:16]}",
        packet_id=packet.packet_id,
        device_id=packet.device_id,
        zone_id=packet.zone_id,
        received_at=packet.received_at,
        telemetry_data=telemetry_data,
        c4_assessment_id=assessment.assessment_id,
        c4_outcome="ACCEPT",
        source_origin=packet.source_origin,
    )


# ---------------------------------------------------------------------------
# DownstreamSink adapter — the C4 -> c4_accepted_telemetry -> C1 handoff
# ---------------------------------------------------------------------------


class AcceptedTelemetrySink:
    """``DownstreamSink`` that persists ACCEPT telemetry for C1.

    ``session`` (the caller's DB session) is accepted for protocol
    compatibility and future Postgres implementation; the reference
    stores manage their own durability.
    """

    def __init__(self, store: AcceptedTelemetryStore) -> None:
        self._store = store
        self.delivered: list[AcceptedTelemetryRecord] = []

    def accept(self, packet, assessment, session=None) -> bool:
        record = record_from_assessment(packet, assessment)
        inserted = self._store.insert(record)
        if inserted:
            self.delivered.append(record)
        return inserted


# ---------------------------------------------------------------------------
# In-memory reference store
# ---------------------------------------------------------------------------


class InMemoryAcceptedTelemetryStore:
    def __init__(self) -> None:
        self._rows: dict[str, AcceptedTelemetryRecord] = {}
        self._lock = threading.Lock()

    def insert(self, record: AcceptedTelemetryRecord) -> bool:
        with self._lock:
            if record.packet_id in self._rows:
                return False
            self._rows[record.packet_id] = record
            return True

    def get_by_packet_id(self, packet_id: str):
        with self._lock:
            return self._rows.get(packet_id)

    def list_records(self, *, zone_id=None, source_origin=None, limit=500):
        with self._lock:
            rows = list(self._rows.values())
        if zone_id is not None:
            rows = [r for r in rows if r.zone_id == zone_id]
        if source_origin is not None:
            rows = [r for r in rows if r.source_origin is source_origin]
        return rows[:limit]

    def count(self) -> int:
        with self._lock:
            return len(self._rows)


# ---------------------------------------------------------------------------
# SQLite store — real durable table for development/demo
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS c4_accepted_telemetry (
    observation_id   TEXT PRIMARY KEY,
    packet_id        TEXT NOT NULL UNIQUE,
    device_id        TEXT NOT NULL,
    zone_id          TEXT NOT NULL,
    received_at      TEXT NOT NULL,
    telemetry_data   TEXT NOT NULL,
    c4_assessment_id TEXT NOT NULL,
    c4_outcome       TEXT NOT NULL DEFAULT 'ACCEPT',
    source_origin    TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_c4_accepted_zone
    ON c4_accepted_telemetry(zone_id, received_at);
CREATE INDEX IF NOT EXISTS ix_c4_accepted_origin
    ON c4_accepted_telemetry(source_origin);
"""


class SqliteAcceptedTelemetryStore:
    """File-backed ``c4_accepted_telemetry`` table (dev/demo).

    Production uses the Core-approved Postgres table + migration; see
    STAGED_INGEST_PROPOSAL.md for the proposed DDL.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._lock = threading.RLock()
        self._memory_conn: sqlite3.Connection | None = None
        if self._path == ":memory:":
            # Each new connection would get a fresh empty DB — share one.
            self._memory_conn = self._connect()
            self._memory_conn.executescript(_SCHEMA)
            self._memory_conn.commit()
        else:
            with self._connect() as conn:
                conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        if self._path == ":memory:" and self._memory_conn is not None:
            return self._memory_conn
        conn = sqlite3.connect(self._path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @staticmethod
    def _to_record(row: sqlite3.Row) -> AcceptedTelemetryRecord:
        return AcceptedTelemetryRecord(
            observation_id=row["observation_id"],
            packet_id=row["packet_id"],
            device_id=row["device_id"],
            zone_id=row["zone_id"],
            received_at=_parse_dt(row["received_at"]),
            telemetry_data=json.loads(row["telemetry_data"]),
            c4_assessment_id=row["c4_assessment_id"],
            c4_outcome=row["c4_outcome"],
            source_origin=SourceOrigin(row["source_origin"]),
            created_at=_parse_dt(row["created_at"]),
        )

    def insert(self, record: AcceptedTelemetryRecord) -> bool:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO c4_accepted_telemetry ("
                    "observation_id, packet_id, device_id, zone_id, "
                    "received_at, telemetry_data, c4_assessment_id, "
                    "c4_outcome, source_origin, created_at"
                    ") VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        record.observation_id, record.packet_id,
                        record.device_id, record.zone_id,
                        record.received_at.isoformat(),
                        json.dumps(record.telemetry_data),
                        record.c4_assessment_id, record.c4_outcome,
                        record.source_origin.value,
                        record.created_at.isoformat(),
                    ),
                )
                conn.commit()
                return cur.rowcount > 0

    def get_by_packet_id(self, packet_id: str):
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM c4_accepted_telemetry WHERE packet_id=?",
                    (packet_id,),
                ).fetchone()
                return self._to_record(row) if row else None

    def list_records(self, *, zone_id=None, source_origin=None, limit=500):
        sql = "SELECT * FROM c4_accepted_telemetry"
        clauses, params = [], []
        if zone_id is not None:
            clauses.append("zone_id=?")
            params.append(zone_id)
        if source_origin is not None:
            clauses.append("source_origin=?")
            params.append(source_origin.value)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY received_at LIMIT ?"
        params.append(limit)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
                return [self._to_record(r) for r in rows]

    def count(self) -> int:
        with self._lock:
            with self._connect() as conn:
                return conn.execute(
                    "SELECT COUNT(*) AS n FROM c4_accepted_telemetry"
                ).fetchone()["n"]


def _parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
