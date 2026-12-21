"""Controlled historical sequence recovery for isolated research tests."""

from dataclasses import dataclass
from datetime import datetime

from cryptography import x509
from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.packet_envelope import (
    PacketFormatError,
    parse_envelope,
)
from components.c4_trust.research_recovery_store import (
    PostgresResearchRecoveryStore,
    ResearchRecoveryReceipt,
)
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import SourceOrigin

RESEARCH_HISTORICAL_DDL = """
CREATE TABLE c4_research_historical_recovery (
    request_id TEXT PRIMARY KEY
        REFERENCES c4_research_recovery_grants(request_id),
    device_id TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    boot_id TEXT NOT NULL,
    sequence_no NUMERIC(20, 0) NOT NULL,
    packet_id TEXT NOT NULL,
    payload_sha256 CHAR(64) NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    recovered_at TIMESTAMPTZ NOT NULL,
    live_sequence_no NUMERIC(20, 0) NOT NULL,
    source_origin TEXT NOT NULL
        CHECK (source_origin = 'SIMULATED'),
    recovery_provenance TEXT NOT NULL
        CHECK (recovery_provenance = 'LATE_ORIGINAL'),
    UNIQUE (device_id, packet_id),
    UNIQUE (device_id, boot_id, sequence_no)
)
"""


@dataclass(frozen=True)
class ResearchHistoricalReceipt:
    authorization: ResearchRecoveryReceipt
    observed_at: datetime
    live_sequence_no: int
    recovery_provenance: str = "LATE_ORIGINAL"


class PostgresResearchHistoricalRecovery:
    """Temporary-table-only historical recovery prototype.

    Does not forward observations to C1 or modify live replay state.
    The caller must commit or roll back the complete operation.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def _require_isolated_tables(self) -> None:
        if not self._session.in_transaction():
            raise RuntimeError("Active transaction required")

        for name in (
            "c4_devices",
            "c4_replay_packets",
            "c4_replay_sessions",
            "c4_research_recovery_grants",
            "c4_research_historical_recovery",
        ):
            isolated = self._session.execute(
                text("""
                    SELECT EXISTS (
                        SELECT 1
                        FROM pg_class
                        WHERE oid = to_regclass(:name)
                          AND relnamespace = pg_my_temp_schema()
                          AND relpersistence = 't'
                    )
                """),
                {"name": name},
            ).scalar_one()

            if not isolated:
                raise RuntimeError(
                    "Connection-local research tables required"
                )

    def process(
        self,
        request_id: str,
        raw_envelope: bytes,
        proof_signature: bytes,
        *,
        verifier: SignatureVerifier,
        certificate: x509.Certificate,
        at_time: datetime,
        source_origin: SourceOrigin,
    ) -> ResearchHistoricalReceipt | None:

        if source_origin is not SourceOrigin.SIMULATED:
            return None

        self._require_isolated_tables()

        if not isinstance(raw_envelope, bytes):
            return None

        try:
            packet = parse_envelope(raw_envelope)
        except (PacketFormatError, ValueError, TypeError):
            return None

        params = {
            "device_id": packet.device_id,
            "boot_id": packet.boot_id,
            "packet_id": packet.packet_id,
            "sequence_no": packet.sequence_no,
        }

        enabled = self._session.execute(
            text("""
                SELECT enabled
                FROM c4_devices
                WHERE device_id = :device_id
                FOR UPDATE
            """),
            params,
        ).scalar_one_or_none()

        if enabled is not True:
            return None

        latest = self._session.execute(
            text("""
                SELECT last_sequence_no
                FROM c4_replay_sessions
                WHERE device_id = :device_id
                  AND boot_id = :boot_id
            """),
            params,
        ).scalar_one_or_none()

        if latest is None or packet.sequence_no >= latest:
            return None

        already_recorded = self._session.execute(
            text("""
                SELECT EXISTS (
                    SELECT 1
                    FROM c4_replay_packets
                    WHERE device_id = :device_id
                      AND (
                          packet_id = :packet_id
                          OR (
                              boot_id = :boot_id
                              AND sequence_no = :sequence_no
                          )
                      )
                )
            """),
            params,
        ).scalar_one()

        if already_recorded:
            return None

        known_gap = self._session.execute(
            text("""
                SELECT
                    EXISTS (
                        SELECT 1
                        FROM c4_replay_packets
                        WHERE device_id = :device_id
                          AND boot_id = :boot_id
                          AND sequence_no < :sequence_no
                    )
                    AND
                    EXISTS (
                        SELECT 1
                        FROM c4_replay_packets
                        WHERE device_id = :device_id
                          AND boot_id = :boot_id
                          AND sequence_no > :sequence_no
                    )
            """),
            params,
        ).scalar_one()

        if not known_gap:
            return None

        receipt = PostgresResearchRecoveryStore(
            self._session
        ).consume(
            request_id,
            raw_envelope,
            proof_signature,
            verifier=verifier,
            certificate=certificate,
            at_time=at_time,
            source_origin=source_origin,
        )

        if receipt is None:
            return None

        self._session.execute(
            text("""
                INSERT INTO c4_replay_packets (
                    device_id,
                    packet_id,
                    payload_sha256,
                    sequence_no,
                    boot_id
                )
                VALUES (
                    :device_id,
                    :packet_id,
                    :digest,
                    :sequence_no,
                    :boot_id
                )
            """),
            {
                **params,
                "digest": receipt.payload_sha256,
            },
        )

        self._session.execute(
            text("""
                INSERT INTO c4_research_historical_recovery (
                    request_id,
                    device_id,
                    zone_id,
                    boot_id,
                    sequence_no,
                    packet_id,
                    payload_sha256,
                    observed_at,
                    recovered_at,
                    live_sequence_no,
                    source_origin,
                    recovery_provenance
                )
                VALUES (
                    :request_id,
                    :device_id,
                    :zone_id,
                    :boot_id,
                    :sequence_no,
                    :packet_id,
                    :digest,
                    :observed_at,
                    :recovered_at,
                    :live_sequence_no,
                    'SIMULATED',
                    'LATE_ORIGINAL'
                )
            """),
            {
                **params,
                "request_id": receipt.request_id,
                "zone_id": packet.zone_id,
                "digest": receipt.payload_sha256,
                "observed_at": packet.observed_at,
                "recovered_at": receipt.consumed_at,
                "live_sequence_no": int(latest),
            },
        )

        return ResearchHistoricalReceipt(
            authorization=receipt,
            observed_at=packet.observed_at,
            live_sequence_no=int(latest),
        )
