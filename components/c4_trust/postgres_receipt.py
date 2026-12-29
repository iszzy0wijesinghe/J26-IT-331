"""PostgreSQL gateway receipt store for C4 (GNXRCPT1).

Table DDL (C4-owned proposal; production migration requires Core
approval, same pattern as ``c4_ingest_inbox``)::

    CREATE TABLE c4_gateway_receipts (
        staging_id    TEXT PRIMARY KEY,
        packet_id     TEXT NOT NULL,
        device_id     TEXT NOT NULL,
        wire_sha256   BYTEA NOT NULL,
        disposition   TEXT NOT NULL,
        receipt       BYTEA NOT NULL,
        issuer_id     TEXT NOT NULL,
        key_id        TEXT NOT NULL,
        issued_at_ms  BIGINT NOT NULL,
        created_at    TIMESTAMPTZ NOT NULL
    );

A receipt row is written only AFTER the inbox decision is durably
committed, so a persisted receipt always reflects an authoritative
terminal outcome. Receipts are derived data: if issuance fails after a
durable decision, the packet simply has no receipt until retried by
operational recovery — the security decision itself is unaffected.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.gateway_receipt import IssuedReceipt, ReceiptError

_COLUMNS = (
    "staging_id, packet_id, device_id, wire_sha256, disposition, "
    "receipt, issuer_id, key_id, issued_at_ms, created_at"
)


class PostgresReceiptStore:
    """Self-contained store matching the ``ReceiptStore`` protocol."""

    def __init__(
        self,
        session_factory: Callable[[], AbstractContextManager[Session]],
    ) -> None:
        self._session_factory = session_factory

    @staticmethod
    def _record(row) -> IssuedReceipt:
        values = dict(row)
        values["wire_sha256"] = bytes(values["wire_sha256"])
        values["receipt"] = bytes(values["receipt"])
        return IssuedReceipt(
            staging_id=values["staging_id"],
            packet_id=values["packet_id"],
            device_id=values["device_id"],
            wire_sha256=values["wire_sha256"],
            disposition=values["disposition"],
            receipt=values["receipt"],
            issuer_id=values["issuer_id"],
            key_id=values["key_id"],
            issued_at_ms=values["issued_at_ms"],
        )

    def save(self, record: IssuedReceipt) -> None:
        if not record.staging_id:
            raise ReceiptError("Receipt requires a staging_id")
        with self._session_factory() as session:
            with session.begin():
                session.execute(
                    text(f"""
                        INSERT INTO c4_gateway_receipts ({_COLUMNS})
                        VALUES (
                            :staging_id, :packet_id, :device_id, :wire_sha256,
                            :disposition, :receipt, :issuer_id, :key_id,
                            :issued_at_ms, :created_at
                        )
                        ON CONFLICT (staging_id) DO NOTHING
                    """),
                    {
                        "staging_id": record.staging_id,
                        "packet_id": record.packet_id,
                        "device_id": record.device_id,
                        "wire_sha256": record.wire_sha256,
                        "disposition": record.disposition,
                        "receipt": record.receipt,
                        "issuer_id": record.issuer_id,
                        "key_id": record.key_id,
                        "issued_at_ms": record.issued_at_ms,
                        "created_at": datetime.now(UTC),
                    },
                )

    def get(self, staging_id: str) -> IssuedReceipt | None:
        with self._session_factory() as session:
            row = session.execute(
                text(f"""
                    SELECT {_COLUMNS} FROM c4_gateway_receipts
                    WHERE staging_id = :staging_id
                """),
                {"staging_id": staging_id},
            ).mappings().one_or_none()
        return self._record(row) if row is not None else None
