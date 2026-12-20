"""Transaction-bound PostgreSQL behavioral decision storage."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.behavioral_decisions import (
    BehavioralDecision,
    BehavioralDecisionConflict,
)


class PostgresBehavioralDecisionStore:
    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _validate_key(
        device_id: str,
        packet_id: str,
        payload_sha256: str,
    ) -> None:
        if not device_id or not packet_id:
            raise ValueError("Missing behavioral decision identity")

        if (
            len(payload_sha256) != 64
            or any(c not in "0123456789abcdef" for c in payload_sha256)
        ):
            raise ValueError("Invalid payload SHA-256")

    def load(
        self,
        device_id: str,
        packet_id: str,
        payload_sha256: str,
    ) -> BehavioralDecision | None:
        self._validate_key(device_id, packet_id, payload_sha256)

        row = self._session.execute(
            text("""
                SELECT payload_sha256, score, model_version,
                       model_unavailable, threshold
                FROM c4_behavioral_decisions
                WHERE device_id = :device_id
                  AND packet_id = :packet_id
            """),
            {
                "device_id": device_id,
                "packet_id": packet_id,
            },
        ).mappings().one_or_none()

        if row is None:
            return None

        if row["payload_sha256"] != payload_sha256:
            raise BehavioralDecisionConflict(
                "Packet identity has conflicting payload content"
            )

        return BehavioralDecision(
            score=row["score"],
            model_version=row["model_version"],
            model_unavailable=row["model_unavailable"],
            threshold=row["threshold"],
        )

    def save(
        self,
        device_id: str,
        packet_id: str,
        payload_sha256: str,
        decision: BehavioralDecision,
    ) -> None:
        self._validate_key(device_id, packet_id, payload_sha256)

        self._session.execute(
            text("""
                INSERT INTO c4_behavioral_decisions (
                    device_id,
                    packet_id,
                    payload_sha256,
                    score,
                    model_version,
                    model_unavailable,
                    threshold
                )
                VALUES (
                    :device_id,
                    :packet_id,
                    :payload_sha256,
                    :score,
                    :model_version,
                    :model_unavailable,
                    :threshold
                )
                ON CONFLICT (device_id, packet_id) DO NOTHING
            """),
            {
                "device_id": device_id,
                "packet_id": packet_id,
                "payload_sha256": payload_sha256,
                "score": decision.score,
                "model_version": decision.model_version,
                "model_unavailable": decision.model_unavailable,
                "threshold": decision.threshold,
            },
        )

        existing = self.load(
            device_id,
            packet_id,
            payload_sha256,
        )

        if existing != decision:
            raise BehavioralDecisionConflict(
                "Original behavioral decision cannot be overwritten"
            )
