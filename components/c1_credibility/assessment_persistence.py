"""C1 runtime decision persistence. No DDL, transaction control, or receipt creation.

One immutable runtime decision per Core observation. Reanalysis needs a separate
policy. A reference is usable by C4 only after the entire callback returns.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite
from typing import TYPE_CHECKING, Protocol

from apps.observability.publish import from_c1
from components.c1_credibility.assessment_service import AssessmentService
from components.c1_credibility.context_provider import (
    ContextBindings,
    InMemoryPlanSource,
    Plan,
    PlanSource,
)
from components.c1_credibility.handoff_processor import (
    Batch,
    BlockedPacket,
    C1Processor,
    prepare_observations,
)
from components.c1_credibility.inference_adapter import ModelIdentity
from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import (
    AssessmentContext,
    C1ContextStatus,
    C1CredibilityLabel,
    ProcessingStatus,
    SourceOrigin,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from components.c4_trust.c1_handoff import C1HandoffItem


def _encode(value):
    if isinstance(value, datetime) and value.utcoffset() is not None:
        return value.astimezone(UTC).isoformat()
    if isinstance(value, timedelta):
        return [value.days, value.seconds, value.microseconds]
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError("Unsupported persistence value")


def _json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False, default=_encode
    )


def _digest(value):
    return sha256(_json(value).encode()).hexdigest()


def _key(kind, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing identity")
    return kind + "_" + _digest(["geonex.c1.runtime.v1", kind, value])


def assessment_id(observation_id: str) -> str:
    """The Core packet ID + positional measurement already defines the observation."""
    return _key("C1A", observation_id)


def processing_reference(accepted_id: str) -> str:
    return _key("C1B", accepted_id)


def identify(plan: Plan) -> Plan:
    """Apply the runtime ID policy without editing any shared object."""
    return replace(
        plan,
        routes=tuple(
            replace(r, assessment_id=assessment_id(r.observation_id)) for r in plan.routes
        ),
    )


def _transaction(session):
    if not session.in_transaction() or not session.is_active:
        raise BlockedPacket("ACTIVE_TRANSACTION_REQUIRED")


def plan_digest(plan: Plan) -> str:
    """Fingerprint a frozen plan, including ordered snapshot contents and route versions.

    For retry checks the source must retain the exact original input order and
    membership. Never recompute the expected digest from the retry candidate.
    """
    return _digest(["geonex.plan.v1", asdict(identify(plan))])


@dataclass(frozen=True, slots=True)
class PinnedSource:
    """Compare a reconstructed candidate to an independently retained original pin."""

    source: PlanSource
    lookup: Callable[[Session, str], str | None]

    def get_plan(self, session: Session, packet_id: str) -> Plan:
        _transaction(session)
        expected = self.lookup(session, packet_id)
        if not expected:
            raise BlockedPacket("RETRY_PIN_UNAVAILABLE")
        plan = self.source.get_plan(session, packet_id)
        if (
            plan is None
            or plan.target.packet.packet_id != packet_id
            or plan_digest(plan) != expected
        ):
            raise BlockedPacket("RETRY_PLAN_MISMATCH")
        return plan


def original_packet(session: Session, packet_id: str) -> TelemetryPacket:
    """Read a pre-existing Core packet. Its existence alone conveys no C4 trust."""
    from database.models import TelemetryPacketRecord

    _transaction(session)
    row = session.get(TelemetryPacketRecord, packet_id)
    if row is None or row.packet_id != packet_id:
        raise BlockedPacket("ORIGINAL_PACKET_UNAVAILABLE")
    return TelemetryPacket.model_validate(
        {k: getattr(row, k) for k in TelemetryPacket.model_fields}
    )


@dataclass(frozen=True, slots=True)
class Document:
    observation_id: str
    assessment_id: str
    reference: str
    body: str


class Store(Protocol):
    """Use the same caller transaction with unique observation and assessment keys.
    Never replace an existing result. Concurrent insert conflicts must propagate.
    """

    def find(self, session: Session, observation_id: str) -> Document | None: ...
    def add(self, session: Session, document: Document) -> None: ...


@dataclass(frozen=True, slots=True)
class SQLStore:
    """Injected SQLAlchemy columns in one approved table, body stored as text.
    Caller supplies unique observation and assessment keys. No schema assumptions
    about shared project tables. Only use against the worker's transactional bind.
    """

    observation: object
    assessment: object
    reference: object
    body: object

    def __post_init__(self):
        columns = (self.observation, self.assessment, self.reference, self.body)
        if len({id(c) for c in columns}) != 4 or any(
            c.table is not self.observation.table for c in columns
        ):
            raise ValueError("Expected four distinct columns in one table")
        for key in columns[:2]:
            if not (key.unique or (key.primary_key and len(key.table.primary_key.columns) == 1)):
                raise ValueError("Requires individual unique keys")

    def find(self, session, observation_id):
        from sqlalchemy import select

        _transaction(session)
        row = session.execute(
            select(self.observation, self.assessment, self.reference, self.body).where(
                self.observation == observation_id
            )
        ).one_or_none()
        return None if row is None else Document(*row)

    def add(self, session, document):
        _transaction(session)
        session.execute(
            self.observation.table.insert().values(
                {
                    self.observation: document.observation_id,
                    self.assessment: document.assessment_id,
                    self.reference: document.reference,
                    self.body: document.body,
                }
            )
        )


def documents(plan: Plan, batch: Batch) -> tuple[Document, ...]:
    """Validate all results and materialize detached records before the first write."""
    target = plan.target
    packet = target.packet
    readings = prepare_observations(packet)
    targets = [r for r in readings if r.sensor_type.upper() == "SOIL_MOISTURE"]
    if (
        not targets
        or batch.readings != readings
        or len(targets) != len(batch.results)
        or batch.accepted_id != target.accepted_id
        or batch.c4_assessment_id != target.c4_assessment_id
    ):
        raise BlockedPacket("BATCH_LINEAGE")
    ref = processing_reference(target.accepted_id)
    fingerprint = plan_digest(plan)
    routes = {r.observation_id: r for r in plan.routes}
    result = []
    for reading, outcome in zip(targets, batch.results, strict=True):
        obs = reading.observation
        oid = obs.observation_id
        aid = assessment_id(oid)
        route = routes.get(oid)
        trace = outcome.trace
        a = C1CredibilityAssessment.model_validate(outcome.assessment.model_dump())
        probs = a.class_probabilities
        if (
            not probs
            or set(probs) != set(C1CredibilityLabel)
            or not all(isfinite(x) for x in probs.values())
            or abs(sum(probs.values()) - 1) > 1e-6
            or a.confidence != probs[a.credibility_label]
            or a.credibility_label != max(C1CredibilityLabel, key=probs.__getitem__)
        ):
            raise BlockedPacket("INVALID_SCORES")
        if (
            route is None
            or route.known_at > plan.as_of
            or route.assessment_id != aid
            or route.voltage_mapping is None
            or trace.voltage_reference != route.voltage_mapping.reference
            or a.schema_version != "1.0"
            or a.assessment_id != aid
            or trace.assessment_id != aid
            or a.observation_id != oid
            or trace.observation != obs
            or trace.c4_assessment_id != target.c4_assessment_id
            or trace.available_at != target.available_at
            or trace.as_of != plan.as_of
            or a.generated_at < plan.as_of
            or a.test_run_id != obs.test_run_id
            or a.correlation_id != obs.correlation_id
            or a.processing_status != ProcessingStatus.OK
            or a.assessment_context != AssessmentContext.RUNTIME
            or trace.assessment_context != a.assessment_context
            or trace.context_status != a.context_status
            or a.context_status not in (C1ContextStatus.COMPLETE, C1ContextStatus.PARTIAL)
            or any(
                getattr(trace, k) != getattr(obs, k)
                for k in (
                    "packet_id",
                    "zone_id",
                    "device_id",
                    "source_origin",
                    "test_run_id",
                    "observed_at",
                    "received_at",
                )
            )
            or outcome.model != ModelIdentity()
            or a.model_version != outcome.model.model_version
            or outcome.evidence != from_c1(a, obs)
        ):
            raise BlockedPacket("ASSESSMENT_LINEAGE")
        body = _json(
            dict(
                format_version=1,
                accepted_id=target.accepted_id,
                c4_assessment_id=target.c4_assessment_id,
                accepted_at=target.accepted_at,
                processing_reference=ref,
                measurement_index=reading.index,
                sensor_type=reading.sensor_type,
                channel=reading.channel,
                snapshot_reference=plan.snapshot.reference,
                plan_sha256=fingerprint,
                route_reference=route.reference,
                route_known_at=route.known_at,
                manifest_digest=_digest(json.loads(plan.manifest_json)),
                observation_id=oid,
                assessment=a,
                model=asdict(outcome.model),
                trace=asdict(trace),
                evidence=outcome.evidence,
            )
        )
        result.append(Document(oid, aid, ref, body))
    return tuple(result)


def stage(
    session: Session, plan: Plan, batch: Batch, store: Store, *, allow_exact_duplicate: bool = True
) -> str:
    """Exact restaging is idempotent. Never repair a partial batch or issue a receipt."""
    _transaction(session)
    rows = documents(plan, batch)
    old = tuple(store.find(session, r.observation_id) for r in rows)
    if any(r is not None for r in old):
        if old != rows:
            raise BlockedPacket("PERSISTENCE_CONFLICT")
        if not allow_exact_duplicate:
            raise BlockedPacket("ALREADY_STAGED_CHECK_RECEIPT")
        return rows[0].reference
    for row in rows:
        store.add(session, row)
    session.flush()
    if tuple(store.find(session, r.observation_id) for r in rows) != rows:
        raise BlockedPacket("PERSISTENCE_READBACK_FAILED")
    return rows[0].reference


@dataclass(frozen=True, slots=True)
class PersistentProcessor:
    """Load once per callback. Source must pin the same plan across rolled-back attempts."""

    service: AssessmentService
    source: PlanSource
    store: Store
    origin: SourceOrigin

    def __call__(self, session: Session, item: C1HandoffItem) -> str:
        _transaction(session)
        if item.packet.source_origin is not self.origin:
            raise BlockedPacket("ORIGIN_MISMATCH")
        raw = self.source.get_plan(session, item.packet.packet_id)
        if raw is None:
            raise BlockedPacket("CONTEXT_PLAN_UNAVAILABLE")
        plan = identify(raw)

        def write(s, batch):
            if s is not session:
                raise BlockedPacket("TRANSACTION_MISMATCH")
            return stage(s, plan, batch, self.store, allow_exact_duplicate=False)

        bindings = ContextBindings(InMemoryPlanSource((plan,)), write)
        return C1Processor(self.service, bindings, self.origin)(session, item)
