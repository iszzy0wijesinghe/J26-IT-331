"""Read existing C4/Core records without owning publication or transactions.

Core certifies committed availability and pinned membership. A row's created_at
or existence in the caller's transaction is not proof of committed availability.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from components.c1_credibility.assessment_persistence import Document, Store, original_packet
from components.c1_credibility.context_provider import Accepted
from components.c1_credibility.downstream_eligibility import DirectEligibility, review_direct
from components.c1_credibility.handoff_processor import BlockedPacket
from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import SensorObservation, TelemetryPacket
from shared.enums import RecoveryProvenance, SourceOrigin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    # isort: split
    from components.c4_trust.accepted_telemetry import AcceptedTelemetryRecord


def _require_transaction(session: Session) -> None:
    if not session.in_transaction() or not session.is_active:
        raise BlockedPacket("ACTIVE_TRANSACTION_REQUIRED")


@dataclass(frozen=True, slots=True)
class AcceptedReference:
    """One member of an independently retained, Core-certified history plan."""

    packet_id: str
    accepted_id: str
    c4_assessment_id: str
    accepted_at: datetime
    available_at: datetime


def validate_accepted(
    record: AcceptedTelemetryRecord,
    original: TelemetryPacket,
    reference: AcceptedReference,
    *,
    zone_id: str,
    origin: SourceOrigin,
    test_run_id: str | None,
    as_of: datetime,
    observed_through: datetime,
) -> Accepted:
    """Validate the reviewed C4 projection against the original normalized packet."""
    if not (
        record.c4_outcome == "ACCEPT"
        and record.packet_id == original.packet_id == reference.packet_id
        and record.observation_id == reference.accepted_id
        and record.c4_assessment_id == reference.c4_assessment_id
        and record.zone_id == original.zone_id == zone_id
        and record.device_id == original.device_id
        and record.source_origin is original.source_origin is origin
        and original.test_run_id == test_run_id
        and record.received_at == original.received_at
        and isinstance(origin, SourceOrigin)
    ):
        raise BlockedPacket("ACCEPTED_REFERENCE_MISMATCH")
    data = record.telemetry_data
    required = {"observed_at", "boot_id", "sequence_no", "measurements", "device_health"}
    optional = {"correlation_id", "test_run_id"}
    if not isinstance(data, dict) or not required <= data.keys() <= required | optional:
        raise BlockedPacket("C4_PROJECTION_MISMATCH")
    try:
        projection = TelemetryPacket.model_validate(
            dict(
                data,
                schema_version="1.0",
                packet_id=record.packet_id,
                device_id=record.device_id,
                zone_id=record.zone_id,
                received_at=record.received_at,
                source_origin=record.source_origin,
            )
        )
        if any(
            getattr(original, key) != getattr(projection, key)
            for key in TelemetryPacket.model_fields
            if key not in {"transport", "security"}
        ):
            raise BlockedPacket("C4_PROJECTION_MISMATCH")
        accepted = Accepted.from_packet(
            original,
            accepted_id=reference.accepted_id,
            c4_assessment_id=reference.c4_assessment_id,
            accepted_at=reference.accepted_at,
            available_at=reference.available_at,
        )
        if (
            as_of.utcoffset() is None
            or observed_through.utcoffset() is None
            or accepted.available_at > as_of
            or original.observed_at > observed_through
        ):
            raise BlockedPacket("HISTORY_NOT_VISIBLE")
    except (TypeError, ValueError, AttributeError, OverflowError) as exc:
        raise BlockedPacket("INVALID_ACCEPTED_HISTORY") from exc
    return accepted


def read_accepted(
    session: Session,
    reference: AcceptedReference,
    *,
    zone_id: str,
    origin: SourceOrigin,
    test_run_id: str | None,
    as_of: datetime,
    observed_through: datetime,
) -> Accepted:
    """Read one pinned history member; never enumerate or expand membership."""
    from components.c4_trust.postgres_accepted import PostgresAcceptedTelemetryStore

    _require_transaction(session)
    record = PostgresAcceptedTelemetryStore(session).get_by_packet_id(reference.packet_id)
    if record is None:
        raise BlockedPacket("ACCEPTED_HISTORY_UNAVAILABLE")
    return validate_accepted(
        record,
        original_packet(session, reference.packet_id),
        reference,
        zone_id=zone_id,
        origin=origin,
        test_run_id=test_run_id,
        as_of=as_of,
        observed_through=observed_through,
    )


@dataclass(frozen=True, slots=True)
class C1Handover:
    """C1 evidence for Core review; not a GoldenObservation or publication."""

    observation: SensorObservation
    assessment: C1CredibilityAssessment
    trust: C4TrustAssessment
    document: Document
    accepted_id: str
    c1_visible_at: datetime
    eligibility: DirectEligibility


def read_handover(
    session: Session,
    store: Store,
    observation_id: str,
    trust: C4TrustAssessment,
    *,
    origin: SourceOrigin,
    test_run_id: str | None,
    provenance: RecoveryProvenance,
    c1_visible_at: datetime,
    as_of: datetime,
) -> C1Handover:
    """Read verified direct evidence with Core-certified committed visibility.

    ANOMALY remains diagnostic only. The caller owns Golden IDs, publication
    time, recovery authorization, and all transaction completion.
    """
    from database.models import SensorObservationRecord

    _require_transaction(session)
    document = store.find(session, observation_id)
    row = session.get(SensorObservationRecord, observation_id)
    if document is None or row is None:
        raise BlockedPacket("C1_HANDOVER_UNAVAILABLE")
    observation = SensorObservation.model_validate(
        {key: getattr(row, key) for key in SensorObservation.model_fields}
    )
    if observation.observation_id != observation_id:
        raise BlockedPacket("C1_HANDOVER_ID_MISMATCH")
    decision = review_direct(
        document,
        observation,
        trust,
        origin=origin,
        test_run_id=test_run_id,
        provenance=provenance,
        c1_visible_at=c1_visible_at,
        as_of=as_of,
    )
    if not decision.diagnostic_context:
        raise BlockedPacket(decision.reason)
    body = json.loads(document.body)
    return C1Handover(
        observation,
        C1CredibilityAssessment.model_validate(body["assessment"]),
        C4TrustAssessment.model_validate(trust.model_dump()),
        document,
        body["accepted_id"],
        c1_visible_at,
        decision,
    )
