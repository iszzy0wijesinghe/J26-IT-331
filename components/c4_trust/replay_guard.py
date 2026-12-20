"""Authenticated replay protection for GeoNex C4 telemetry (Part 4).

Replay state consists of:

- per (device_id, boot_id) ``last_sequence`` — highest accepted sequence
  number in that session;
- per device_id ``packet_ids`` — bounded OrderedDict of
  packet_id -> payload_sha256 retained across session resets, so
  conflicting packet_id reuse is always detected.

Decision semantics (documented protocol policy):

- New session (new boot_id) with restarted/lower sequence: ACCEPTED as a
  legitimate reboot/session reset — sequence tracking restarts while
  packet_id memory persists. Informational reason ``SESSION_RESET``.
- sequence_no <= last_sequence within the same live session:
    * identical packet_id AND identical payload hash ->
      ``DUPLICATE_IDEMPOTENT``: a byte-identical retransmission. NOT
      treated as an attack; downstream deduplicates by packet_id.
    * otherwise -> ``REJECT_REPLAY`` (replayed/rolled-back sequence).
- sequence_no > last_sequence: ``ACCEPT_NEW`` (gaps are informational,
  ``SEQUENCE_GAP`` — packet loss is normal on LoRa).
- packet_id seen before with a DIFFERENT payload hash ->
  ``REJECT_PACKET_ID_CONFLICT`` regardless of sequence or session.

State is only advanced for ACCEPT_NEW outcomes; rejected and duplicate
packets never move ``last_sequence`` forward. Check-and-record is atomic
under a lock, so concurrent submissions cannot both advance state.

Persistence: ``export_state``/``import_state`` provide a JSON-serializable
snapshot for development and testing. PRODUCTION REQUIREMENT: durable
replay state must live in the Core database (per-device rows updated with
atomic compare-and-swap) — that requires a Core-owned migration and is
proposed separately. This in-memory implementation is development-only
and does not survive restarts.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class ReplayStatus(StrEnum):
    ACCEPT_NEW = "ACCEPT_NEW"
    DUPLICATE_IDEMPOTENT = "DUPLICATE_IDEMPOTENT"
    REJECT_REPLAY = "REJECT_REPLAY"


@dataclass(frozen=True)
class ReplayDecision:
    status: ReplayStatus
    reason_codes: tuple[str, ...]

    @property
    def accepted(self) -> bool:
        return self.status in (
            ReplayStatus.ACCEPT_NEW,
            ReplayStatus.DUPLICATE_IDEMPOTENT,
        )

    @property
    def is_idempotent_duplicate(self) -> bool:
        return self.status is ReplayStatus.DUPLICATE_IDEMPOTENT


@dataclass
class _SessionState:
    last_sequence: int = -1


class ReplayGuard:
    """In-memory replay guard. See module docstring for persistence notes."""

    def __init__(self, *, max_remembered_packets: int = 4096) -> None:
        if max_remembered_packets <= 0:
            raise ValueError("max_remembered_packets must be positive")
        self._max_packets = max_remembered_packets
        self._lock = threading.Lock()
        # device_id -> {boot_id -> _SessionState}
        self._sessions: dict[str, dict[str, _SessionState]] = {}
        # device_id -> OrderedDict(packet_id -> payload_sha256)
        self._packet_ids: dict[str, OrderedDict[str, str]] = {}

    # -- core check ---------------------------------------------------------

    def evaluate(
        self,
        *,
        device_id: str,
        boot_id: str,
        sequence_no: int,
        packet_id: str,
        payload_sha256: str,
    ) -> ReplayDecision:
        """Atomically check and (for ACCEPT_NEW) record replay state.

        Must only be called for packets that already passed signature
        verification — unauthenticated packets never reach this point and
        therefore cannot advance state.
        """
        if (
            not device_id
            or not boot_id
            or not packet_id
            or not payload_sha256
            or not isinstance(sequence_no, int)
            or isinstance(sequence_no, bool)
            or sequence_no < 0
        ):
            return ReplayDecision(
                ReplayStatus.REJECT_REPLAY, ("REPLAY_INVALID_INPUT",)
            )

        with self._lock:
            seen = self._packet_ids.setdefault(device_id, OrderedDict())

            # Device-wide packet-id check precedes session logic.
            if packet_id in seen:
                if seen[packet_id] == payload_sha256:
                    return ReplayDecision(
                        ReplayStatus.DUPLICATE_IDEMPOTENT,
                        ("DUPLICATE_RETRANSMISSION",),
                    )
                return ReplayDecision(
                    ReplayStatus.REJECT_REPLAY,
                    ("REPLAY_PACKET_ID_CONFLICT",),
                )

            device_sessions = self._sessions.setdefault(device_id, {})
            session = device_sessions.get(boot_id)
            session_reset = session is None and bool(device_sessions)
            if session is None:
                session = _SessionState()
                device_sessions[boot_id] = session

            if session.last_sequence >= 0 and sequence_no <= session.last_sequence:
                # Same live session, non-increasing sequence with unseen
                # packet_id: replayed or rolled-back sequence.
                return ReplayDecision(
                    ReplayStatus.REJECT_REPLAY, ("REPLAY_SEQUENCE_REUSE",)
                )

            reasons: list[str] = []
            if session_reset:
                reasons.append("SESSION_RESET")
            if (
                session.last_sequence >= 0
                and sequence_no > session.last_sequence + 1
            ):
                reasons.append("SEQUENCE_GAP")

            session.last_sequence = sequence_no
            seen[packet_id] = payload_sha256
            seen.move_to_end(packet_id)
            while len(seen) > self._max_packets:
                seen.popitem(last=False)

            return ReplayDecision(ReplayStatus.ACCEPT_NEW, tuple(reasons))

    # -- state export / import (development persistence) ---------------------

    def export_state(self) -> dict[str, Any]:
        """JSON-serializable snapshot of replay state (dev/test use)."""
        with self._lock:
            return {
                "sessions": {
                    device: {
                        boot: {"last_sequence": s.last_sequence}
                        for boot, s in boots.items()
                    }
                    for device, boots in self._sessions.items()
                },
                "packet_ids": {
                    device: dict(ids) for device, ids in self._packet_ids.items()
                },
            }

    def import_state(self, state: dict[str, Any]) -> None:
        """Restore replay state from ``export_state`` output."""
        with self._lock:
            self._sessions = {
                device: {
                    boot: _SessionState(last_sequence=int(s["last_sequence"]))
                    for boot, s in boots.items()
                }
                for device, boots in state.get("sessions", {}).items()
            }
            self._packet_ids = {
                device: OrderedDict(ids)
                for device, ids in state.get("packet_ids", {}).items()
            }
