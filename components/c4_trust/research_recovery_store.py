"""Transactional single-use research recovery authorization storage."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from cryptography import x509
from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.research_recovery import (
    ResearchRecoveryGrant,
    verify_research_recovery,
)
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import SourceOrigin

RESEARCH_RECOVERY_GRANTS_DDL = """
CREATE TABLE c4_research_recovery_grants (
    request_id TEXT PRIMARY KEY,
    challenge CHAR(64) NOT NULL UNIQUE,
    device_id TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    boot_id TEXT NOT NULL,
    sequence_no NUMERIC(20, 0) NOT NULL,
    observed_not_before TIMESTAMPTZ NOT NULL,
    observed_not_after TIMESTAMPTZ NOT NULL,
    issued_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    source_origin TEXT NOT NULL
        CHECK (source_origin = 'SIMULATED'),
    consumed_at TIMESTAMPTZ,
    consumed_packet_id TEXT,
    consumed_payload_sha256 CHAR(64),
    CHECK (
        observed_not_before <= observed_not_after
        AND observed_not_after <= issued_at
        AND issued_at < expires_at
    ),
    CHECK (
        sequence_no >= 0
        AND sequence_no <= 18446744073709551615
    ),
    CHECK (
        (
            consumed_at IS NULL
            AND consumed_packet_id IS NULL
            AND consumed_payload_sha256 IS NULL
        )
        OR
        (
            consumed_at IS NOT NULL
            AND consumed_packet_id IS NOT NULL
            AND consumed_payload_sha256 IS NOT NULL
        )
    )
)
"""


@dataclass(frozen=True)
class ResearchRecoveryReceipt:
    request_id: str
    device_id: str
    packet_id: str
    boot_id: str
    sequence_no: int
    payload_sha256: str
    consumed_at: datetime


class PostgresResearchRecoveryStore:
    """Research grant storage. The caller owns the transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def _require_transaction(self) -> None:
        if not self._session.in_transaction():
            raise RuntimeError("Active transaction required")

    def register(
        self,
        grant: ResearchRecoveryGrant,
        *,
        source_origin: SourceOrigin,
    ) -> None:
        """Register a server-issued research authorization."""

        self._require_transaction()

        if source_origin is not SourceOrigin.SIMULATED:
            raise ValueError("Simulation-only recovery authorization")

        if not isinstance(grant, ResearchRecoveryGrant):
            raise TypeError("Validated research grant required")

        self._session.execute(
            text("""
                INSERT INTO c4_research_recovery_grants (
                    request_id,
                    challenge,
                    device_id,
                    zone_id,
                    boot_id,
                    sequence_no,
                    observed_not_before,
                    observed_not_after,
                    issued_at,
                    expires_at,
                    source_origin
                )
                VALUES (
                    :request_id,
                    :challenge,
                    :device_id,
                    :zone_id,
                    :boot_id,
                    :sequence_no,
                    :observed_not_before,
                    :observed_not_after,
                    :issued_at,
                    :expires_at,
                    'SIMULATED'
                )
            """),
            {
                "request_id": grant.request_id,
                "challenge": grant.challenge,
                "device_id": grant.device_id,
                "zone_id": grant.zone_id,
                "boot_id": grant.boot_id,
                "sequence_no": grant.sequence_no,
                "observed_not_before": grant.observed_not_before,
                "observed_not_after": grant.observed_not_after,
                "issued_at": grant.issued_at,
                "expires_at": grant.expires_at,
            },
        )

    def consume(
        self,
        request_id: str,
        raw_envelope: bytes,
        proof_signature: bytes,
        *,
        verifier: SignatureVerifier,
        certificate: x509.Certificate,
        at_time: datetime,
        source_origin: SourceOrigin,
    ) -> ResearchRecoveryReceipt | None:
        """Verify and provisionally consume a grant atomically.

        A receipt is durable only after the caller commits.
        This method does not make telemetry eligible for C1.
        """

        self._require_transaction()

        if source_origin is not SourceOrigin.SIMULATED:
            return None

        if not isinstance(raw_envelope, bytes):
            return None

        row = self._session.execute(
            text("""
                SELECT *
                FROM c4_research_recovery_grants
                WHERE request_id = :request_id
                FOR UPDATE
            """),
            {"request_id": request_id},
        ).mappings().one_or_none()

        if (
            row is None
            or row["consumed_at"] is not None
            or row["source_origin"] != "SIMULATED"
        ):
            return None

        grant = ResearchRecoveryGrant(
            request_id=row["request_id"],
            challenge=row["challenge"],
            device_id=row["device_id"],
            zone_id=row["zone_id"],
            boot_id=row["boot_id"],
            sequence_no=int(row["sequence_no"]),
            observed_not_before=row["observed_not_before"],
            observed_not_after=row["observed_not_after"],
            issued_at=row["issued_at"],
            expires_at=row["expires_at"],
        )

        verified = verify_research_recovery(
            grant,
            raw_envelope,
            proof_signature,
            verifier=verifier,
            certificate=certificate,
            at_time=at_time,
            source_origin=source_origin,
        )

        if not verified:
            return None

        packet = parse_envelope(raw_envelope)

        digest = sha256(
            packet.canonical_bytes
        ).hexdigest()

        updated = self._session.execute(
            text("""
                UPDATE c4_research_recovery_grants
                SET consumed_at = :consumed_at,
                    consumed_packet_id = :packet_id,
                    consumed_payload_sha256 = :digest
                WHERE request_id = :request_id
                  AND consumed_at IS NULL
                RETURNING request_id
            """),
            {
                "request_id": request_id,
                "consumed_at": at_time,
                "packet_id": packet.packet_id,
                "digest": digest,
            },
        ).scalar_one_or_none()

        if updated is None:
            return None

        return ResearchRecoveryReceipt(
            request_id=request_id,
            device_id=packet.device_id,
            packet_id=packet.packet_id,
            boot_id=packet.boot_id,
            sequence_no=packet.sequence_no,
            payload_sha256=digest,
            consumed_at=at_time,
        )
