"""C4 ingest pipeline — the component's outbound contract (C4-owned).

Ties together the full trust path for one arriving telemetry packet::

    raw envelope
      -> parse_envelope            (strict c4pkt/1 parsing)
      -> signed_packet_to_telemetry (C4 adapter -> TelemetryPacket)
      -> C4TrustService.assess_and_publish (gate + behavioral ML +
         evidence staged in the CALLER's transaction)
      -> routing:
           ACCEPT     -> downstream.accept(packet, assessment)
           QUARANTINE -> evidence only; downstream NOT called
           REJECT     -> evidence only; downstream NOT called

Downstream contract
-------------------
``downstream`` is any object implementing::

    def accept(self, packet: TelemetryPacket,
               assessment: C4TrustAssessment) -> None: ...

This is the seam where Core wires C1 credibility / C3 forecasting once
those components are integrated. C4 does NOT implement downstream
logic — it only guarantees that ``accept`` is invoked exclusively for
ACCEPT-routed packets, after evidence has been staged, inside the same
transaction boundary the caller controls.

Fail-closed guarantees
----------------------
- Malformed envelopes raise ``PacketFormatError`` before any assessment.
- Adapter mismatches (device/zone vs server-authorized values) raise
  ``TelemetryAdapterError``.
- Evidence publication errors propagate — no ACCEPT without evidence.
- Downstream errors propagate — the caller's transaction rolls back,
  so a downstream failure cannot leave an ACCEPT without its consumer.
- QUARANTINE and REJECT never reach downstream.
- Nothing here commits; the caller owns ``session.commit()``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from components.c4_trust.freshness import RecoveryContext
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.service import C4TrustService
from components.c4_trust.telemetry_adapter import signed_packet_to_telemetry
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import C4RoutingOutcome, SourceOrigin


class DownstreamSink(Protocol):
    """Receives ONLY trusted (ACCEPT-routed) packets.

    Implementations (C1 credibility, C3 forecasting, the
    ``c4_accepted_telemetry`` adapter, or a Core orchestrator) must
    treat ``packet`` as already C4-verified. ``session`` is the caller's
    database session so downstream writes can join the same transaction
    as the evidence publication (atomic accept+deliver); it may be None
    for stores that manage their own durability.
    """

    def accept(
        self,
        packet: TelemetryPacket,
        assessment: C4TrustAssessment,
        session: Any | None = None,
    ) -> None: ...


def ingest_signed_packet(
    service: C4TrustService,
    raw: bytes | str | dict,
    *,
    session: Any,
    received_at: datetime,
    source_origin: SourceOrigin,
    expected_device_id: str,
    expected_zone: str,
    at_time: datetime | None = None,
    recovery_context: RecoveryContext | None = None,
    operating_mode: str = "IDLE",
    expected_interval_seconds: float | None = None,
    correlation_id: str | None = None,
    test_run_id: str | None = None,
    downstream: DownstreamSink | None = None,
    publisher: Any | None = None,
) -> C4TrustAssessment:
    """Run the full C4 trust pipeline for one arriving packet.

    Returns the ``C4TrustAssessment``. Evidence is always staged via the
    service (all routing outcomes are audited). ``downstream.accept`` is
    invoked only when ``routing_outcome == ACCEPT``.

    Raises:
        PacketFormatError: malformed envelope (map to HTTP 400).
        TelemetryAdapterError: adapter contract violation (defense in
            depth; unreachable after a passed gate in normal flow).
        Any publisher/downstream exception propagates (fail closed).
    """
    signed = parse_envelope(raw)
    packet = signed_packet_to_telemetry(
        signed,
        received_at=received_at,
        source_origin=source_origin,
        expected_device_id=expected_device_id,
        expected_zone=expected_zone,
        correlation_id=correlation_id,
        test_run_id=test_run_id,
    )
    assessment = service.assess_and_publish(
        raw,
        packet=packet,
        session=session,
        expected_device_id=expected_device_id,
        expected_zone=expected_zone,
        at_time=at_time,
        recovery_context=recovery_context,
        operating_mode=operating_mode,
        expected_interval_seconds=expected_interval_seconds,
        correlation_id=correlation_id,
        test_run_id=test_run_id,
        publisher=publisher,
    )
    # Idempotent retransmissions are re-confirmed as ACCEPT for the
    # caller's retry-safety, but must NOT be delivered downstream a
    # second time — C1/C3 would double-count the observation.
    is_duplicate = "DUPLICATE_RETRANSMISSION" in assessment.reason_codes
    if (
        assessment.routing_outcome is C4RoutingOutcome.ACCEPT
        and not is_duplicate
        and downstream is not None
    ):
        downstream.accept(packet, assessment, session)
    return assessment
