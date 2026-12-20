"""C4 temporary ingest inbox — durable staging for raw signed packets.

This is the C4-owned half of the "temporary table" design. It stores the
UNTOUCHED wire envelope plus the server-resolved identity/zone, and
tracks processing status so a worker can drain it safely:

    PENDING -> PROCESSING -> ACCEPTED | QUARANTINED | REJECTED | FAILED

Concurrency model
-----------------
``claim_next`` is atomic in every store implementation:

- ``InMemoryInboxStore``: single lock around select+update.
- ``SqliteInboxStore``: ``BEGIN IMMEDIATE`` write transaction — the
  SELECT and conditional UPDATE are serialized, so two workers can never
  claim the same row.

``complete``/``requeue`` are guarded by ``claimed_by`` so a worker whose
lease expired cannot overwrite a record another worker has since claimed.

Crash recovery
--------------
A worker that dies mid-processing leaves rows in PROCESSING. Call
``recover_expired(now, lease_seconds)`` (or let the worker do it) to
return them to PENDING. Attempts are incremented at claim time, so a
crash-looping record eventually exhausts ``max_attempts`` -> FAILED.

Postgres note
-------------
The production target is the proposed ``c4_ingest_inbox`` table in
TimescaleDB (see experiments/c4/STAGED_INGEST_PROPOSAL.md). That table
and its Alembic migration are Core-owned and require approval (Q6), so
no Postgres implementation ships yet — same pattern as
``persistence.SecurityStateStore``.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from shared.enums import SourceOrigin


class InboxStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    ACCEPTED = "ACCEPTED"
    QUARANTINED = "QUARANTINED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


TERMINAL_STATUSES = frozenset(
    {InboxStatus.ACCEPTED, InboxStatus.QUARANTINED,
     InboxStatus.REJECTED, InboxStatus.FAILED}
)


class InboxError(Exception):
    """Base class for inbox store failures."""


class ClaimConflictError(InboxError):
    """Raised when completing/requeueing a record this worker no longer
    owns (lease expired and another worker claimed it)."""


@dataclass
class InboxRecord:
    """One staged raw packet awaiting C4 assessment."""

    staging_id: str
    raw_envelope: bytes
    received_at: datetime
    expected_device_id: str
    expected_zone: str
    source_origin: SourceOrigin
    correlation_id: str | None = None
    # Filled in as processing progresses:
    packet_id: str | None = None
    device_id: str | None = None
    zone_id: str | None = None
    status: InboxStatus = InboxStatus.PENDING
    assessment_id: str | None = None
    routing_outcome: str | None = None
    error_code: str | None = None
    error_detail: str | None = None
    attempts: int = 0
    max_attempts: int = 3
    claimed_by: str | None = None
    claimed_at: datetime | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    processed_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "staging_id": self.staging_id,
            "packet_id": self.packet_id,
            "device_id": self.device_id,
            "zone_id": self.zone_id,
            "raw_envelope": self.raw_envelope,
            "received_at": self.received_at,
            "expected_device_id": self.expected_device_id,
            "expected_zone": self.expected_zone,
            "source_origin": self.source_origin.value,
            "correlation_id": self.correlation_id,
            "status": self.status.value,
            "assessment_id": self.assessment_id,
            "routing_outcome": self.routing_outcome,
            "error_code": self.error_code,
            "error_detail": self.error_detail,
            "attempts": self.attempts,
            "max_attempts": self.max_attempts,
            "claimed_by": self.claimed_by,
            "claimed_at": self.claimed_at,
            "created_at": self.created_at,
            "processed_at": self.processed_at,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> InboxRecord:
        return cls(
            staging_id=d["staging_id"],
            packet_id=d.get("packet_id"),
            device_id=d.get("device_id"),
            zone_id=d.get("zone_id"),
            raw_envelope=d["raw_envelope"],
            received_at=_parse_dt(d["received_at"]),
            expected_device_id=d["expected_device_id"],
            expected_zone=d["expected_zone"],
            source_origin=SourceOrigin(d["source_origin"]),
            correlation_id=d.get("correlation_id"),
            status=InboxStatus(d["status"]),
            assessment_id=d.get("assessment_id"),
            routing_outcome=d.get("routing_outcome"),
            error_code=d.get("error_code"),
            error_detail=d.get("error_detail"),
            attempts=d.get("attempts", 0),
            max_attempts=d.get("max_attempts", 3),
            claimed_by=d.get("claimed_by"),
            claimed_at=_parse_dt(d["claimed_at"]) if d.get("claimed_at") else None,
            created_at=_parse_dt(d["created_at"]),
            processed_at=_parse_dt(d["processed_at"]) if d.get("processed_at") else None,
        )


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    dt = datetime.fromisoformat(str(value))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _fmt_dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


class InboxStore(Protocol):
    """Port for the temporary ingest inbox."""

    def enqueue(self, record: InboxRecord) -> bool:
        """Insert a PENDING record. Returns False if staging_id exists."""
        ...

    def claim_next(
        self, worker_id: str, now: datetime
    ) -> InboxRecord | None:
        """Atomically claim the oldest eligible PENDING record for ``worker_id``.

        Returns the claimed record (status=PROCESSING, attempts+1) or
        None when no record is eligible for processing.
        """
        ...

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
        """Mark a claimed record with its terminal outcome.

        Raises ClaimConflictError if the record is no longer claimed by
        ``worker_id``.
        """
        ...

    def requeue(self, staging_id: str, worker_id: str, now: datetime) -> None:
        """Return a claimed record to PENDING for a later retry."""
        ...

    def recover_expired(
        self, now: datetime, lease_seconds: float
    ) -> int:
        """Return PROCESSING records whose claim lease expired to
        PENDING. Returns the number recovered."""
        ...

    def get(self, staging_id: str) -> InboxRecord | None:
        ...

    def counts_by_status(self) -> dict[str, int]:
        ...


# ---------------------------------------------------------------------------
# In-memory reference store (tests / development)
# ---------------------------------------------------------------------------


class InMemoryInboxStore:
    def __init__(self) -> None:
        self._rows: dict[str, InboxRecord] = {}
        self._lock = threading.Lock()

    def enqueue(self, record: InboxRecord) -> bool:
        with self._lock:
            if record.staging_id in self._rows:
                return False
            self._rows[record.staging_id] = record
            return True

    def claim_next(self, worker_id: str, now: datetime) -> InboxRecord | None:
        with self._lock:
            processing_devices = {
                r.expected_device_id
                for r in self._rows.values()
                if r.status is InboxStatus.PROCESSING
            }

            pending = sorted(
                (
                    r for r in self._rows.values()
                    if r.status is InboxStatus.PENDING
                    and r.expected_device_id not in processing_devices
                ),
                key=lambda r: (r.received_at, r.created_at, r.staging_id),
            )
            if not pending:
                return None
            rec = pending[0]
            rec.status = InboxStatus.PROCESSING
            rec.claimed_by = worker_id
            rec.claimed_at = now
            rec.attempts += 1
            return rec

    def complete(self, staging_id: str, worker_id: str, *, status: InboxStatus,
                 now: datetime, packet_id=None, device_id=None, zone_id=None,
                 assessment_id=None, routing_outcome=None,
                 error_code=None, error_detail=None) -> None:
        with self._lock:
            rec = self._require_claim(staging_id, worker_id)
            rec.status = status
            rec.packet_id = packet_id or rec.packet_id
            rec.device_id = device_id or rec.device_id
            rec.zone_id = zone_id or rec.zone_id
            rec.assessment_id = assessment_id
            rec.routing_outcome = routing_outcome
            rec.error_code = error_code
            rec.error_detail = error_detail
            rec.processed_at = now

    def requeue(self, staging_id: str, worker_id: str, now: datetime) -> None:
        with self._lock:
            rec = self._require_claim(staging_id, worker_id)
            rec.status = InboxStatus.PENDING
            rec.claimed_by = None
            rec.claimed_at = None

    def recover_expired(self, now: datetime, lease_seconds: float) -> int:
        cutoff = now - timedelta(seconds=lease_seconds)
        with self._lock:
            n = 0
            for rec in self._rows.values():
                if (rec.status is InboxStatus.PROCESSING
                        and rec.claimed_at is not None
                        and rec.claimed_at < cutoff):
                    rec.status = InboxStatus.PENDING
                    rec.claimed_by = None
                    rec.claimed_at = None
                    n += 1
            return n

    def get(self, staging_id: str) -> InboxRecord | None:
        with self._lock:
            rec = self._rows.get(staging_id)
            return rec

    def counts_by_status(self) -> dict[str, int]:
        with self._lock:
            counts: dict[str, int] = {}
            for rec in self._rows.values():
                counts[rec.status.value] = counts.get(rec.status.value, 0) + 1
            return counts

    def _require_claim(self, staging_id: str, worker_id: str) -> InboxRecord:
        rec = self._rows.get(staging_id)
        if rec is None:
            raise InboxError(f"unknown staging_id {staging_id!r}")
        if rec.status is not InboxStatus.PROCESSING or rec.claimed_by != worker_id:
            raise ClaimConflictError(
                f"{staging_id!r} not claimed by {worker_id!r}")
        return rec


# ---------------------------------------------------------------------------
# SQLite store — a real durable table for development/demo use
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS c4_ingest_inbox (
    staging_id        TEXT PRIMARY KEY,
    packet_id         TEXT,
    device_id         TEXT,
    zone_id           TEXT,
    raw_envelope      BLOB NOT NULL,
    received_at       TEXT NOT NULL,
    expected_device_id TEXT NOT NULL,
    expected_zone     TEXT NOT NULL,
    source_origin     TEXT NOT NULL,
    correlation_id    TEXT,
    status            TEXT NOT NULL DEFAULT 'PENDING',
    assessment_id     TEXT,
    routing_outcome   TEXT,
    error_code        TEXT,
    error_detail      TEXT,
    attempts          INTEGER NOT NULL DEFAULT 0,
    max_attempts      INTEGER NOT NULL DEFAULT 3,
    claimed_by        TEXT,
    claimed_at        TEXT,
    created_at        TEXT NOT NULL,
    processed_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_c4_inbox_status
    ON c4_ingest_inbox(status, received_at);
"""

_COLUMNS = (
    "staging_id", "packet_id", "device_id", "zone_id", "raw_envelope",
    "received_at", "expected_device_id", "expected_zone", "source_origin",
    "correlation_id", "status", "assessment_id", "routing_outcome",
    "error_code", "error_detail", "attempts", "max_attempts", "claimed_by",
    "claimed_at", "created_at", "processed_at",
)


class SqliteInboxStore:
    """File-backed inbox using a real SQLite table.

    Suitable for local development and the demo. NOT the production
    store — production uses the proposed Postgres ``c4_ingest_inbox``
    table once Core approves the migration.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        # RLock: claim_next holds it while calling self.get().
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> InboxRecord:
        d = {c: row[c] for c in _COLUMNS}
        if isinstance(d["raw_envelope"], memoryview):
            d["raw_envelope"] = bytes(d["raw_envelope"])
        return InboxRecord.from_dict(d)

    def enqueue(self, record: InboxRecord) -> bool:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO c4_ingest_inbox ("
                    + ", ".join(_COLUMNS) + ") VALUES ("
                    + ", ".join("?" for _ in _COLUMNS) + ")",
                    tuple(self._value(record, c) for c in _COLUMNS),
                )
                conn.commit()
                return cur.rowcount > 0

    def claim_next(self, worker_id: str, now: datetime) -> InboxRecord | None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    """
                    SELECT queued.staging_id
                    FROM c4_ingest_inbox AS queued
                    WHERE queued.status = 'PENDING'
                      AND NOT EXISTS (
                          SELECT 1
                          FROM c4_ingest_inbox AS active
                          WHERE active.expected_device_id =
                                queued.expected_device_id
                            AND active.status = 'PROCESSING'
                      )
                    ORDER BY queued.received_at,
                             queued.created_at,
                             queued.staging_id
                    LIMIT 1
                    """
                ).fetchone()
                if row is None:
                    conn.commit()
                    return None
                sid = row["staging_id"]
                cur = conn.execute(
                    "UPDATE c4_ingest_inbox SET status='PROCESSING', "
                    "claimed_by=?, claimed_at=?, attempts=attempts+1 "
                    "WHERE staging_id=? AND status='PENDING'",
                    (worker_id, _fmt_dt(now), sid),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return None
                return self.get(sid)
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def complete(self, staging_id: str, worker_id: str, *,
                 status: InboxStatus, now: datetime, packet_id=None,
                 device_id=None, zone_id=None, assessment_id=None,
                 routing_outcome=None, error_code=None,
                 error_detail=None) -> None:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE c4_ingest_inbox SET status=?, packet_id=?, "
                    "device_id=?, zone_id=?, assessment_id=?, "
                    "routing_outcome=?, error_code=?, error_detail=?, "
                    "processed_at=? WHERE staging_id=? "
                    "AND status='PROCESSING' AND claimed_by=?",
                    (status.value, packet_id, device_id, zone_id,
                     assessment_id, routing_outcome, error_code,
                     error_detail, _fmt_dt(now), staging_id, worker_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    raise ClaimConflictError(
                        f"{staging_id!r} not claimed by {worker_id!r}")

    def requeue(self, staging_id: str, worker_id: str, now: datetime) -> None:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE c4_ingest_inbox SET status='PENDING', "
                    "claimed_by=NULL, claimed_at=NULL "
                    "WHERE staging_id=? AND status='PROCESSING' "
                    "AND claimed_by=?",
                    (staging_id, worker_id),
                )
                conn.commit()
                if cur.rowcount == 0:
                    raise ClaimConflictError(
                        f"{staging_id!r} not claimed by {worker_id!r}")

    def recover_expired(self, now: datetime, lease_seconds: float) -> int:
        cutoff = _fmt_dt(now - timedelta(seconds=lease_seconds))
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "UPDATE c4_ingest_inbox SET status='PENDING', "
                    "claimed_by=NULL, claimed_at=NULL "
                    "WHERE status='PROCESSING' AND claimed_at < ?",
                    (cutoff,),
                )
                conn.commit()
                return cur.rowcount

    def get(self, staging_id: str) -> InboxRecord | None:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM c4_ingest_inbox WHERE staging_id=?",
                    (staging_id,),
                ).fetchone()
                return self._row_to_record(row) if row else None

    def counts_by_status(self) -> dict[str, int]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT status, COUNT(*) AS n FROM c4_ingest_inbox "
                    "GROUP BY status"
                ).fetchall()
                return {r["status"]: r["n"] for r in rows}

    @staticmethod
    def _value(record: InboxRecord, col: str) -> Any:
        if col == "raw_envelope":
            return record.raw_envelope
        v = getattr(record, col)
        if isinstance(v, datetime):
            return _fmt_dt(v)
        if isinstance(v, InboxStatus):
            return v.value
        if isinstance(v, SourceOrigin):
            return v.value
        return v
