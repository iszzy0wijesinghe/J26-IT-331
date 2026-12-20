"""Transaction-bound PostgreSQL replay protection."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.replay_guard import ReplayDecision, ReplayStatus

MAX_SEQUENCE_NO = (1 << 64) - 1


class PostgresReplayGuard:
    """Database-backed replay protection.

    The caller owns the database transaction. This class never commits.
    All replay operations for one device use the same device-row lock.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _reject(reason: str) -> ReplayDecision:
        return ReplayDecision(
            ReplayStatus.REJECT_REPLAY,
            (reason,),
        )

    def evaluate(
        self,
        *,
        device_id: str,
        boot_id: str,
        sequence_no: int,
        packet_id: str,
        payload_sha256: str,
    ) -> ReplayDecision:
        if (
            not all(
                isinstance(value, str) and value
                for value in (
                    device_id,
                    boot_id,
                    packet_id,
                    payload_sha256,
                )
            )
            or not isinstance(sequence_no, int)
            or isinstance(sequence_no, bool)
            or not 0 <= sequence_no <= MAX_SEQUENCE_NO
            or len(payload_sha256) != 64
            or any(char not in "0123456789abcdef" for char in payload_sha256)
        ):
            return self._reject("REPLAY_INVALID_INPUT")

        params = {
            "device_id": device_id,
            "boot_id": boot_id,
            "sequence_no": sequence_no,
            "packet_id": packet_id,
            "payload_sha256": payload_sha256,
        }

        # Serialize replay operations for this registered device.
        enabled = self._session.execute(
            text(
                """
                SELECT enabled
                FROM c4_devices
                WHERE device_id = :device_id
                FOR UPDATE
                """
            ),
            params,
        ).scalar_one_or_none()

        if enabled is not True:
            return self._reject("REPLAY_DEVICE_NOT_ACTIVE")

        # Detect packet-id duplicates and content conflicts.
        known_hash = self._session.execute(
            text(
                """
                SELECT payload_sha256
                FROM c4_replay_packets
                WHERE device_id = :device_id
                  AND packet_id = :packet_id
                """
            ),
            params,
        ).scalar_one_or_none()

        if known_hash is not None:
            if known_hash == payload_sha256:
                return ReplayDecision(
                    ReplayStatus.DUPLICATE_IDEMPOTENT,
                    ("DUPLICATE_RETRANSMISSION",),
                )

            return self._reject("REPLAY_PACKET_ID_CONFLICT")

        last_sequence = self._session.execute(
            text(
                """
                SELECT last_sequence_no
                FROM c4_replay_sessions
                WHERE device_id = :device_id
                  AND boot_id = :boot_id
                """
            ),
            params,
        ).scalar_one_or_none()

        reasons = []

        if last_sequence is not None:
            if sequence_no <= last_sequence:
                return self._reject("REPLAY_SEQUENCE_REUSE")

            if sequence_no > last_sequence + 1:
                reasons.append("SEQUENCE_GAP")

        else:
            previous_session = self._session.execute(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM c4_replay_sessions
                        WHERE device_id = :device_id
                    )
                    """
                ),
                params,
            ).scalar_one()

            if previous_session:
                reasons.append("SESSION_RESET")

        self._session.execute(
            text(
                """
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
                    :payload_sha256,
                    :sequence_no,
                    :boot_id
                )
                """
            ),
            params,
        )

        self._session.execute(
            text(
                """
                INSERT INTO c4_replay_sessions (
                    device_id,
                    boot_id,
                    last_sequence_no,
                    last_packet_id
                )
                VALUES (
                    :device_id,
                    :boot_id,
                    :sequence_no,
                    :packet_id
                )
                ON CONFLICT (device_id, boot_id)
                DO UPDATE SET
                    last_sequence_no = EXCLUDED.last_sequence_no,
                    last_packet_id = EXCLUDED.last_packet_id,
                    updated_at = now()
                """
            ),
            params,
        )

        return ReplayDecision(
            ReplayStatus.ACCEPT_NEW,
            tuple(reasons),
        )
