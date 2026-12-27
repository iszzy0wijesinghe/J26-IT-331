"""C4 processor for accepted runtime packets only. No queue or transaction ownership.

Production bindings must resolve an authoritative normalized packet, stable cutoff,
context and assessment IDs on retry. stage_results must durably stage the complete
batch (including C4 links, model and trace) and return its stable reference in the
same session. It must raise on conflicts. No default receipt or evidence-only fallback.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

from components.c1_credibility.assessment_service import (
    Assessed,
    AssessmentRequest,
    AssessmentService,
    require_assessed,
)
from components.c1_credibility.neighbour_features import NeighbourTopology
from components.c1_credibility.rainfall_features import RainInterval, RainStream
from components.c1_credibility.runtime_features import VoltageMapping
from components.c1_credibility.temporal_features import MoistureSlot
from shared.contracts.telemetry import SensorObservation, TelemetryPacket
from shared.enums import AssessmentContext, SourceOrigin
from shared.telemetry.identifiers import make_observation_id

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from components.c4_trust.c1_handoff import C1HandoffItem


class BlockedPacket(RuntimeError):
    """Propagate to C4. A reason is never a successful processing reference."""


@dataclass(frozen=True, slots=True)
class Reading:
    index: int
    sensor_type: str
    channel: str | None
    observation: SensorObservation


def prepare_observations(packet: TelemetryPacket) -> tuple[Reading, ...]:
    """Mirror Core ingestion exactly. Filter only AFTER assigning positional IDs."""
    packet = TelemetryPacket.model_validate(packet.model_dump(mode="python"))
    return tuple(
        Reading(
            i,
            m.sensor_type,
            m.channel,
            SensorObservation(
                observation_id=make_observation_id(packet.packet_id, i),
                **packet.model_dump(
                    include={
                        "schema_version",
                        "packet_id",
                        "device_id",
                        "zone_id",
                        "observed_at",
                        "received_at",
                        "source_origin",
                        "test_run_id",
                        "correlation_id",
                    }
                ),
                **m.model_dump(exclude={"sensor_type", "channel"}),
            ),
        )
        for i, m in enumerate(packet.measurements)
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Delivery:
    original: TelemetryPacket
    available_at: datetime
    as_of: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Context:
    assessment_id: str
    topology: NeighbourTopology
    moisture_history: Iterable[MoistureSlot]
    current_neighbours: Iterable[MoistureSlot]
    rain_stream: RainStream
    rainfall_history: Iterable[RainInterval]
    voltage_mapping: VoltageMapping | None
    manifest: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Batch:
    accepted_id: str
    c4_assessment_id: str
    readings: tuple[Reading, ...]
    results: tuple[Assessed, ...]


class Bindings(Protocol):
    """Required Core integrations. No commits, network effects or fabricated defaults."""

    def resolve(self, session: Session, item: C1HandoffItem) -> Delivery: ...
    def context(self, session: Session, delivery: Delivery, reading: Reading) -> Context | None: ...
    def stage_results(self, session: Session, batch: Batch) -> str: ...


def _persist(session: Session, packet: TelemetryPacket, readings: tuple[Reading, ...]) -> None:
    from apps.ingestion.persistence import persist_telemetry_packet
    from database.models import SensorObservationRecord

    persist_telemetry_packet(session, packet)
    # Core checks existing packets. Also verify their individual observation rows.
    for reading in readings:
        obs = reading.observation
        record = session.get(SensorObservationRecord, obs.observation_id)
        if record is None or any(getattr(record, k) != v for k, v in obs.model_dump().items()):
            raise BlockedPacket("CORE_OBSERVATION_CONFLICT")


def _publish(session: Session, results: tuple[Assessed, ...]) -> None:
    from apps.observability.write import append_evidence

    for result in results:
        append_evidence(session, result.evidence)
    session.flush()


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True, slots=True)
class C1Processor:
    service: AssessmentService
    bindings: Bindings
    origin: SourceOrigin

    def __call__(self, session: Session, item: C1HandoffItem) -> str:
        if not session.in_transaction():
            raise BlockedPacket("TRANSACTION_REQUIRED")
        accepted, c4 = item.observation_id, item.c4_assessment_id
        if not _valid_id(accepted) or not _valid_id(c4):
            raise BlockedPacket("INVALID_HANDOFF_ID")
        packet = item.packet.model_copy(deep=True)
        if packet.source_origin is not self.origin or not isinstance(self.origin, SourceOrigin):
            raise BlockedPacket("ORIGIN_MISMATCH")
        delivery = self.bindings.resolve(session, item)
        original = TelemetryPacket.model_validate(delivery.original.model_dump())
        # The worker omits transport/security. Never replace authoritative metadata.
        if (
            original.message_type != "TELEMETRY"
            or original.schema_version != "1.0"
            or any(
                getattr(original, k) != getattr(packet, k)
                for k in TelemetryPacket.model_fields
                if k not in {"security", "transport"}
            )
        ):
            raise BlockedPacket("C4_PROJECTION_MISMATCH")
        if any(t.utcoffset() is None for t in (delivery.available_at, delivery.as_of)) or not (
            original.observed_at
            <= original.received_at
            <= delivery.available_at
            <= delivery.as_of
            <= datetime.now(UTC)
        ):
            raise BlockedPacket("INVALID_CUTOFF")
        readings = prepare_observations(original)
        targets = [r for r in readings if r.sensor_type.upper() == "SOIL_MOISTURE"]
        if not targets:
            raise BlockedPacket("NO_MOISTURE_TARGET")
        sensors = [r.observation.sensor_instance_id for r in readings]
        if any(sensors.count(r.observation.sensor_instance_id) != 1 for r in targets):
            raise BlockedPacket("AMBIGUOUS_SENSOR")
        ids = set()
        results = []
        for r in targets:
            obs = r.observation
            if obs.value is None or obs.unit != "%":
                raise BlockedPacket("NORMALIZED_PERCENT_REQUIRED")
            context = self.bindings.context(
                session,
                Delivery(
                    original=original.model_copy(deep=True),
                    available_at=delivery.available_at,
                    as_of=delivery.as_of,
                ),
                Reading(r.index, r.sensor_type, r.channel, obs.model_copy(deep=True)),
            )
            if context is None:
                raise BlockedPacket("CONTEXT_UNAVAILABLE")
            key = context.assessment_id
            if not _valid_id(key) or key in ids or key == accepted:
                raise BlockedPacket("INVALID_ASSESSMENT_ID")
            ids.add(key)
            request = AssessmentRequest(
                packet=original,
                observation=obs,
                assessment_id=key,
                c4_assessment_id=c4,
                assessment_context=AssessmentContext.RUNTIME,
                available_at=delivery.available_at,
                as_of=delivery.as_of,
                topology=context.topology,
                moisture_history=context.moisture_history,
                current_neighbours=context.current_neighbours,
                rain_stream=context.rain_stream,
                rainfall_history=context.rainfall_history,
                voltage_mapping=context.voltage_mapping,
                manifest=context.manifest,
            )
            result = require_assessed(self.service.assess(request))
            if (
                result.assessment.observation_id != obs.observation_id
                or result.assessment.assessment_id != key
                or result.trace.c4_assessment_id != c4
                or result.trace.observation != obs
                or result.evidence.observation_id != obs.observation_id
            ):
                raise BlockedPacket("RESULT_MISMATCH")
            results.append(result)
        batch = Batch(accepted, c4, readings, tuple(results))
        _persist(session, original, readings)
        ref = self.bindings.stage_results(session, batch)
        if not _valid_id(ref):
            raise BlockedPacket("MISSING_BATCH_REFERENCE")
        _publish(session, batch.results)
        return ref


def make_worker(factory: Callable[[], Session], processor: C1Processor):
    """Only for an integration checkout containing the reviewed C4 implementation."""
    from components.c4_trust.c1_handoff import PostgresC1HandoffWorker

    return PostgresC1HandoffWorker(factory, processor, source_origin=processor.origin)
