"""Compose C1's existing runtime with the reviewed, transaction-owning C4 worker.

No new schema, queue, calibration, recovery or Golden publication policy.
The caller supplies a Core-owned session factory, approved plan/pin source
and complete assessment store. A blocked delivery is never acknowledged.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from components.c1_credibility.assessment_persistence import (
    PersistentProcessor,
    PinnedSource,
    Store,
    original_packet,
)
from components.c1_credibility.assessment_service import AssessmentBlocked, AssessmentService
from components.c1_credibility.context_provider import InMemoryPlanSource, PlanSource
from components.c1_credibility.handoff_processor import BlockedPacket, make_worker
from components.c1_credibility.inference_adapter import (
    MANIFEST_SHA256,
    MODEL_VERSION,
    verify_artifacts,
)
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import SourceOrigin

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from components.c4_trust.c1_handoff import (
        C1DeliveryReceipt,
        C1HandoffItem,
        PostgresC1HandoffWorker,
    )


class DeliveryBlocked(BlockedPacket):
    """Raised *inside* the worker transaction, returned only after rollback."""

    def __init__(self, item: C1HandoffItem, code: str, *, reasons: tuple[str, ...] = ()):
        super().__init__(code)
        self.packet_id = item.packet.packet_id
        self.accepted_id = item.observation_id
        self.code = code
        self.reasons = reasons


@dataclass(frozen=True, slots=True)
class RuntimeProcessor:
    """Load an authoritative packet and one independently pinned plan per attempt."""

    service: AssessmentService
    source: PinnedSource
    store: Store
    origin: SourceOrigin
    test_run_id: str | None
    manifest_json: str
    allow_rain_context_receipt: bool = False

    def __post_init__(self):
        if not isinstance(self.origin, SourceOrigin):
            raise ValueError("Explicit SourceOrigin required")
        if self.test_run_id is not None and (
            not isinstance(self.test_run_id, str) or not self.test_run_id.strip()
        ):
            raise ValueError("Invalid test run ID")
        if self.origin in (SourceOrigin.SIMULATED, SourceOrigin.SYNTHETIC) and not self.test_run_id:
            raise ValueError("Explicit simulated/synthetic run required")
        if not isinstance(self.source, PinnedSource):
            raise ValueError("Independent durable plan pin required")

    def __call__(self, session: Session, item: C1HandoffItem) -> str:
        try:
            return self._process(session, item)
        except AssessmentBlocked as exc:
            raise DeliveryBlocked(
                item, exc.failure.error.error_code, reasons=exc.failure.reason_codes
            ) from exc
        except BlockedPacket as exc:
            raise DeliveryBlocked(item, str(exc)) from exc

    def _process(self, session: Session, item: C1HandoffItem) -> str:
        if not session.in_transaction() or not session.is_active:
            raise BlockedPacket("ACTIVE_TRANSACTION_REQUIRED")
        packet = item.packet
        if packet.source_origin is not self.origin or packet.test_run_id != self.test_run_id:
            raise BlockedPacket("DELIVERY_SCOPE_MISMATCH")
        if not all(
            isinstance(v, str) and v.strip() for v in (item.observation_id, item.c4_assessment_id)
        ):
            raise BlockedPacket("INVALID_HANDOFF_ID")
        # The C4 projection intentionally lacks original transport/security fields.
        original = original_packet(session, packet.packet_id)
        if (
            original.schema_version != "1.0"
            or original.message_type != "TELEMETRY"
            or any(
                getattr(original, k) != getattr(packet, k)
                for k in TelemetryPacket.model_fields
                if k not in {"transport", "security"}
            )
        ):
            raise BlockedPacket("C4_PROJECTION_MISMATCH")
        if not any(m.sensor_type.upper() == "SOIL_MOISTURE" for m in original.measurements):
            # Deliberately not an assessment or success receipt. C4/Core must agree
            # how the queue advances for accepted but non-C1-target telemetry.
            if (
                self.allow_rain_context_receipt
                and all(
                    m.sensor_type.upper() == "RAINFALL"
                    and m.unit == "mm"
                    and m.value is not None
                    and isfinite(m.value)
                    and m.value >= 0
                    for m in original.measurements
                )
                and original.measurements
            ):
                # Receipt itself is the durable disposition; no ML or Golden write.
                payload = json.dumps(
                    [item.observation_id, item.c4_assessment_id, original.model_dump(mode="json")],
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                return "c1-context-rain-v1:" + sha256(payload.encode()).hexdigest()
            raise BlockedPacket("NO_MOISTURE_TARGET")
        plan = self.source.get_plan(session, packet.packet_id)
        if (
            plan.target.packet != original
            or plan.target.accepted_id != item.observation_id
            or plan.target.c4_assessment_id != item.c4_assessment_id
        ):
            raise BlockedPacket("AUTHORITATIVE_PLAN_MISMATCH")
        if json.loads(plan.manifest_json) != json.loads(self.manifest_json):
            raise BlockedPacket("PLAN_MANIFEST_MISMATCH")
        return PersistentProcessor(
            self.service, InMemoryPlanSource((plan,)), self.store, self.origin
        )(session, item)


@dataclass(frozen=True, slots=True)
class PollResult:
    status: Literal["DELIVERED", "CONTEXT_ONLY", "IDLE", "BLOCKED", "NON_TARGET"]
    receipt: C1DeliveryReceipt | None = None
    packet_id: str | None = None
    accepted_id: str | None = None
    code: str | None = None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Runtime:
    worker: PostgresC1HandoffWorker

    def poll_once(self) -> PollResult:
        """At most one delivery. No auto-retry, skip, commit or receipt creation.

        A known refusal is returned only after C4 exits its transaction. Unknown
        infrastructure/commit errors propagate; do not interpret those as idle.
        """
        try:
            receipt = self.worker.process_next()
        except DeliveryBlocked as exc:
            return PollResult(
                "NON_TARGET" if exc.code == "NO_MOISTURE_TARGET" else "BLOCKED",
                packet_id=exc.packet_id,
                accepted_id=exc.accepted_id,
                code=exc.code,
                reasons=exc.reasons,
            )
        if receipt is None:
            return PollResult("IDLE")
        return PollResult(
            "CONTEXT_ONLY"
            if receipt.processing_reference.startswith("c1-context-rain-v1:")
            else "DELIVERED",
            receipt=receipt,
            packet_id=receipt.packet_id,
            accepted_id=receipt.observation_id,
        )


def compose_runtime(
    *,
    session_factory: Callable[[], Session],
    plan_source: PlanSource,
    pin_lookup: Callable[[Session, str], str | None],
    store: Store,
    model_directory: Path,
    origin: SourceOrigin,
    test_run_id: str | None,
    allow_rain_context_receipt: bool = False,
) -> Runtime:
    """Use database.session.create_session_factory(approved_engine) at composition.

    Does not create an engine, tables or network connections. Requires the actual
    C4 module on an integration checkout, and verified original V2 artifact bytes.
    """
    directory = Path(model_directory).resolve()
    verify_artifacts(directory)
    raw = (directory / f"{MODEL_VERSION}_manifest.json").read_bytes()
    if sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError("Manifest changed during preflight")
    processor = RuntimeProcessor(
        AssessmentService(directory),
        PinnedSource(plan_source, pin_lookup),
        store,
        origin,
        test_run_id,
        raw.decode("utf-8"),
        allow_rain_context_receipt,
    )
    return Runtime(make_worker(session_factory, processor))
