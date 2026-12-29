"""Immutable as-of context plans for C1.6.1.

Inputs are supplied by a trusted, transaction-bound source. This is not a C4
security gate. Only committed ACCEPT packets with authoritative timestamps belong
here, even if C1 has never classified them. A production source must pin an
immutable plan (including registry and interval metadata) across retries.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from components.c1_credibility.feature_schema import validate_manifest
from components.c1_credibility.handoff_processor import (
    Batch,
    BlockedPacket,
    Context,
    Delivery,
    Reading,
    prepare_observations,
)
from components.c1_credibility.neighbour_features import NeighbourTopology
from components.c1_credibility.rainfall_features import CAP, STEP, RainInterval, RainStream
from components.c1_credibility.runtime_features import VoltageMapping
from components.c1_credibility.temporal_features import MoistureSlot, MoistureStream
from shared.contracts.telemetry import SensorObservation, TelemetryPacket
from shared.enums import SourceOrigin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from components.c4_trust.c1_handoff import C1HandoffItem


def _utc(dt: datetime) -> datetime:
    if not isinstance(dt, datetime) or dt.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")
    return dt.astimezone(UTC)


def _id(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Nonblank identity required")


def _json(data: object) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class Accepted:
    """Certified source envelope. accepted_at is committed eligibility time.

    available_at is when the original packet became visible to the context source,
    possibly later than acceptance. Neither is inferred from receipt or created_at.
    JSON storage prevents caller mutation of the validated packet.
    """

    accepted_id: str
    c4_assessment_id: str
    accepted_at: datetime
    available_at: datetime
    packet_json: str

    def __post_init__(self):
        _id(self.accepted_id)
        _id(self.c4_assessment_id)
        packet = TelemetryPacket.model_validate_json(self.packet_json)
        if packet.message_type != "TELEMETRY" or packet.schema_version != "1.0":
            raise ValueError("Unsupported accepted telemetry contract")
        if packet.source_origin in (SourceOrigin.SIMULATED, SourceOrigin.SYNTHETIC):
            _id(packet.test_run_id)
        if not (
            _utc(packet.observed_at)
            <= _utc(packet.received_at)
            <= _utc(self.accepted_at)
            <= _utc(self.available_at)
        ):
            raise ValueError("Invalid accepted chronology")
        object.__setattr__(self, "packet_json", _json(packet.model_dump(mode="json")))
        object.__setattr__(self, "accepted_at", _utc(self.accepted_at))
        object.__setattr__(self, "available_at", _utc(self.available_at))

    @classmethod
    def from_packet(cls, packet: TelemetryPacket, **identity) -> Accepted:
        return cls(packet_json=_json(packet.model_dump(mode="json")), **identity)

    @property
    def packet(self) -> TelemetryPacket:
        return TelemetryPacket.model_validate_json(self.packet_json)


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownGap:
    """Explicit expected-slot evidence, from an approved schedule/monitor only."""

    stream: MoistureStream
    observed_at: datetime
    known_at: datetime
    reference: str

    def __post_init__(self):
        _id(self.reference)
        if _utc(self.observed_at) > _utc(self.known_at):
            raise ValueError("Gap declared before expected observation")


@dataclass(frozen=True, slots=True, kw_only=True)
class RainSpan:
    """Verified interval-depth semantics for a particular accepted measurement.

    The observation timestamp must equal end. A cumulative counter, intensity,
    or unknown interval must not be represented here until normalized upstream.
    """

    observation_id: str
    start: datetime
    end: datetime
    known_at: datetime
    reference: str

    def __post_init__(self):
        _id(self.observation_id)
        _id(self.reference)
        if not _utc(self.start) < _utc(self.end) <= _utc(self.known_at):
            raise ValueError("Invalid interval chronology")


@dataclass(frozen=True, slots=True, kw_only=True)
class Route:
    """Versioned approved per-target configuration, visible by the cutoff."""

    observation_id: str
    assessment_id: str
    topology: NeighbourTopology
    rain_stream: RainStream
    voltage_mapping: VoltageMapping | None
    known_at: datetime
    reference: str

    def __post_init__(self):
        for key in (self.observation_id, self.assessment_id, self.reference):
            _id(key)
        _utc(self.known_at)
        target = self.topology.target
        rain = self.rain_stream
        if (rain.zone_id, rain.source_origin, rain.test_run_id) != (
            target.zone_id,
            target.source_origin,
            target.test_run_id,
        ):
            raise ValueError("Rain route provenance mismatch")


@dataclass(frozen=True, slots=True, kw_only=True)
class Snapshot:
    """Complete immutable accepted input snapshot; no C1-success filter."""

    reference: str
    accepted: tuple[Accepted, ...]
    rain_spans: tuple[RainSpan, ...] = ()
    gaps: tuple[KnownGap, ...] = ()

    def __post_init__(self):
        _id(self.reference)
        for k in ("accepted", "rain_spans", "gaps"):
            object.__setattr__(self, k, tuple(getattr(self, k)))


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    target: Accepted
    as_of: datetime
    snapshot: Snapshot
    routes: tuple[Route, ...]
    manifest_json: str

    def __post_init__(self):
        if self.target.available_at > _utc(self.as_of):
            raise ValueError("Target unavailable at cutoff")
        routes = tuple(self.routes)
        if len({r.observation_id for r in routes}) != len(routes):
            raise ValueError("Duplicate target routes")
        if len({r.assessment_id for r in routes}) != len(routes):
            raise ValueError("Duplicate assessment IDs")
        manifest = json.loads(self.manifest_json)
        validate_manifest(manifest)
        object.__setattr__(self, "routes", routes)
        object.__setattr__(self, "manifest_json", _json(manifest))
        object.__setattr__(self, "as_of", _utc(self.as_of))

    def delivery(self) -> Delivery:
        return Delivery(
            original=self.target.packet, available_at=self.target.available_at, as_of=self.as_of
        )


def _stream(obs: SensorObservation) -> MoistureStream:
    return MoistureStream(
        zone_id=obs.zone_id,
        device_id=obs.device_id,
        sensor_instance_id=obs.sensor_instance_id,
        source_origin=obs.source_origin.value,
        test_run_id=obs.test_run_id,
        calibration_version=obs.calibration_version,
    )


def _depth_stream(obs: SensorObservation) -> RainStream:
    return RainStream(
        zone_id=obs.zone_id,
        device_id=obs.device_id,
        sensor_instance_id=obs.sensor_instance_id,
        source_origin=obs.source_origin.value,
        test_run_id=obs.test_run_id,
        calibration_version=obs.calibration_version,
    )


def _partition(packet: TelemetryPacket):
    return packet.zone_id, packet.source_origin, packet.test_run_id


def _visible(plan: Plan):
    """Filter before conflict checking so future/foreign data cannot affect a result."""
    target = plan.target.packet
    seen = {}
    accepted_ids = {}
    for entry in (*plan.snapshot.accepted, plan.target):
        if entry.available_at > plan.as_of:
            continue
        packet = entry.packet
        if _partition(packet) != _partition(target) or _utc(packet.observed_at) > _utc(
            target.observed_at
        ):
            continue
        for key, previous in ((packet.packet_id, seen), (entry.accepted_id, accepted_ids)):
            if key in previous and previous[key] != entry:
                raise BlockedPacket("CONFLICTING_ACCEPTED_PACKET")
            previous[key] = entry
    for key in sorted(seen):
        entry = seen[key]
        readings = prepare_observations(entry.packet)
        counts = Counter(r.observation.sensor_instance_id for r in readings)
        for reading in readings:
            yield entry, reading, counts[reading.observation.sensor_instance_id] > 1


def _number(obs: SensorObservation, unit: str) -> float | None:
    v = obs.value
    return v if obs.unit == unit and v is not None and isfinite(v) else None


def prepare_context(plan: Plan, reading: Reading) -> Context | None:
    """Return the existing runtime input shape; numerical features stay in C1.3."""
    if reading not in prepare_observations(plan.target.packet):
        raise BlockedPacket("READING_NOT_IN_TARGET")
    obs = reading.observation
    route = next((r for r in plan.routes if r.observation_id == obs.observation_id), None)
    if route is None or _utc(route.known_at) > plan.as_of:
        return None
    if reading.sensor_type.upper() != "SOIL_MOISTURE" or route.topology.target != _stream(obs):
        raise BlockedPacket("CONTEXT_ROUTE_MISMATCH")
    target_at = _utc(obs.observed_at)
    streams = (route.topology.target, *route.topology.neighbours)
    moisture = {s: {} for s in streams}
    rain_obs = {}

    for accepted, r, ambiguous in _visible(plan):
        o = r.observation
        if r.sensor_type.upper() == "SOIL_MOISTURE":
            stream = _stream(o)
            if stream not in moisture:
                continue
            if ambiguous:
                raise BlockedPacket("AMBIGUOUS_CONTEXT_SENSOR")
            slot = MoistureSlot(
                stream=stream,
                observed_at=_utc(o.observed_at),
                available_at=accepted.available_at,
                value_pct=_number(o, "%"),
            )
            prior = moisture[stream].get(slot.observed_at)
            if prior is not None and prior.value_pct != slot.value_pct:
                raise BlockedPacket("CONFLICTING_MOISTURE_SLOT")
            if prior is None or slot.available_at < prior.available_at:
                moisture[stream][slot.observed_at] = slot
        elif _depth_stream(o) == route.rain_stream:
            if ambiguous:
                raise BlockedPacket("AMBIGUOUS_CONTEXT_SENSOR")
            # Explicit RainSpan, not a guessed sensor_type or sampling cadence,
            # establishes interval-depth semantics for this exact measurement.
            rain_obs[o.observation_id] = (accepted, o)

    # A real eligible measurement supersedes an earlier missing-slot declaration.
    for gap in sorted(plan.snapshot.gaps, key=lambda g: (_utc(g.known_at), g.reference)):
        when = _utc(gap.observed_at)
        known = _utc(gap.known_at)
        if gap.stream not in moisture or when > target_at or known > plan.as_of:
            continue
        if when not in moisture[gap.stream]:
            moisture[gap.stream][when] = MoistureSlot(
                stream=gap.stream, observed_at=when, available_at=known, value_pct=None
            )

    history = []
    current = []
    for stream in streams:
        slots = sorted(moisture[stream].values(), key=lambda s: s.observed_at)
        if stream == route.topology.target:
            history.extend(s for s in slots if s.observed_at < target_at)
        elif slots:
            # Actual latest visible sample or explicit gap. The existing module
            # decides freshness and sufficient history, including stale candidates.
            history.extend(slots[:-1])
            current.append(slots[-1])

    rain = []
    lower = target_at - (CAP + 1) * STEP
    spans = {}
    for span in sorted(
        plan.snapshot.rain_spans,
        key=lambda s: (s.observation_id, _utc(s.start), _utc(s.end), _utc(s.known_at), s.reference),
    ):
        if (
            span.observation_id not in rain_obs
            or _utc(span.known_at) > plan.as_of
            or not lower < _utc(span.end) <= target_at
        ):
            continue
        accepted, o = rain_obs[span.observation_id]
        if _utc(o.observed_at) != _utc(span.end):
            raise BlockedPacket("RAIN_END_MISMATCH")
        key = span.observation_id
        bounds = (_utc(span.start), _utc(span.end))
        if key in spans:
            if spans[key] != bounds:
                raise BlockedPacket("CONFLICTING_RAIN_SPAN")
            continue
        spans[key] = bounds
        amount = _number(o, "mm")
        rain.append(
            RainInterval(
                stream=route.rain_stream,
                start=bounds[0],
                end=bounds[1],
                available_at=max(accepted.available_at, _utc(span.known_at)),
                amount_mm=amount if amount is not None and amount >= 0 else None,
            )
        )
    return Context(
        assessment_id=route.assessment_id,
        topology=route.topology,
        moisture_history=tuple(history),
        current_neighbours=tuple(current),
        rain_stream=route.rain_stream,
        rainfall_history=tuple(rain),
        voltage_mapping=route.voltage_mapping,
        manifest=json.loads(plan.manifest_json),
    )


class PlanSource(Protocol):
    """Production implementation must return the same frozen plan on every retry."""

    def get_plan(self, session: Session, packet_id: str) -> Plan | None: ...


class InMemoryPlanSource:
    """Immutable plan index for tests/replay. No database, queue or receipt."""

    def __init__(self, plans: tuple[Plan, ...]):
        index = {}
        for plan in plans:
            key = plan.target.packet.packet_id
            if key in index:
                raise ValueError("Duplicate packet plans")
            index[key] = plan
        self._plans = MappingProxyType(index)

    def get_plan(self, session: Session, packet_id: str) -> Plan | None:
        return self._plans.get(packet_id)


@dataclass(frozen=True, slots=True)
class ContextBindings:
    """Implements C1.6.1 Bindings; full result persistence remains injected."""

    source: PlanSource
    stage: Callable[[Session, Batch], str]

    def _plan(self, session: Session, packet_id: str) -> Plan:
        plan = self.source.get_plan(session, packet_id)
        if plan is None or plan.target.packet.packet_id != packet_id:
            raise BlockedPacket("CONTEXT_PLAN_UNAVAILABLE")
        return plan

    def resolve(self, session: Session, item: C1HandoffItem) -> Delivery:
        plan = self._plan(session, item.packet.packet_id)
        if (plan.target.accepted_id, plan.target.c4_assessment_id) != (
            item.observation_id,
            item.c4_assessment_id,
        ):
            raise BlockedPacket("CONTEXT_HANDOFF_MISMATCH")
        return plan.delivery()

    def context(self, session: Session, delivery: Delivery, reading: Reading) -> Context | None:
        plan = self._plan(session, delivery.original.packet_id)
        if plan.delivery() != delivery:
            raise BlockedPacket("CONTEXT_PLAN_CHANGED")
        return prepare_context(plan, reading)

    def stage_results(self, session: Session, batch: Batch) -> str:
        return self.stage(session, batch)
