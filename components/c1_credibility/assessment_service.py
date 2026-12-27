"""C1 assessment for one eligible measurement. No transaction or receipt ownership.

Only call from a C4-accepted delivery or authorized replay. The caller resolves
stable per-measurement observation/assessment IDs, the C4 reference, approved
topology, voltage mapping, history and as-of cutoff. IDs alone do not prove trust.
Never acknowledge an AssessmentFailure. The C4 worker owns rollback and retry.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from math import fsum, isfinite
from pathlib import Path

from apps.observability.publish import from_c1
from components.c1_credibility.feature_schema import CLASS_NAMES
from components.c1_credibility.inference_adapter import (
    C1InferenceAdapter,
    InferenceError,
    ModelIdentity,
    Prediction,
)
from components.c1_credibility.neighbour_features import NeighbourTopology
from components.c1_credibility.rainfall_features import RainInterval, RainStream
from components.c1_credibility.runtime_features import (
    RuntimeFeatures,
    VoltageMapping,
    assemble_runtime_features,
)
from components.c1_credibility.temporal_features import MoistureSlot
from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.contracts.common import ProcessingError
from shared.contracts.evidence import EvidenceEvent
from shared.contracts.telemetry import SensorObservation, TelemetryPacket
from shared.enums import (
    AssessmentContext,
    C1ContextStatus,
    C1CredibilityLabel,
    ProcessingStatus,
    SourceOrigin,
)

_LABELS = tuple(C1CredibilityLabel(name) for name in CLASS_NAMES)


@dataclass(frozen=True, slots=True, kw_only=True)
class AssessmentRequest:
    """Use packet=item.packet and c4_assessment_id=item.c4_assessment_id.

    observation is a separate Core projection. None represents an unresolved
    measurement, never an invented sensor reading. Supply fresh iterables per call.
    """

    assessment_id: str
    c4_assessment_id: str
    assessment_context: AssessmentContext
    packet: TelemetryPacket
    observation: SensorObservation | None
    available_at: datetime
    as_of: datetime
    topology: NeighbourTopology
    moisture_history: Iterable[MoistureSlot]
    current_neighbours: Iterable[MoistureSlot]
    rain_stream: RainStream
    rainfall_history: Iterable[RainInterval]
    voltage_mapping: VoltageMapping | None
    manifest: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Trace:
    """Retain with the outcome. Core's evidence projection omits some of this data."""

    assessment_id: str
    packet_id: str
    c4_assessment_id: str
    observation: SensorObservation | None
    available_at: datetime
    as_of: datetime
    assessment_context: AssessmentContext
    voltage_reference: str | None
    context_status: C1ContextStatus | None
    source_origin: SourceOrigin
    test_run_id: str | None
    zone_id: str
    device_id: str
    observed_at: datetime
    received_at: datetime


@dataclass(frozen=True, slots=True)
class Assessed:
    trace: Trace
    assessment: C1CredibilityAssessment
    model: ModelIdentity
    evidence: EvidenceEvent


@dataclass(frozen=True, slots=True)
class AssessmentFailure:
    trace: Trace
    error: ProcessingError
    reason_codes: tuple[str, ...]
    missing_features: tuple[str, ...]


type Outcome = Assessed | AssessmentFailure


class AssessmentBlocked(RuntimeError):
    """Propagate out of the future worker callback. Do not turn into a receipt."""

    def __init__(self, failure: AssessmentFailure):
        self.failure = failure
        super().__init__(failure.error.error_code)


def require_assessed(outcome: Outcome) -> Assessed:
    if isinstance(outcome, AssessmentFailure):
        raise AssessmentBlocked(outcome)
    if not isinstance(outcome, Assessed):
        raise TypeError("Expected C1 outcome")
    return outcome


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Expected an aware timestamp")
    return value.astimezone(UTC)


def _check_prediction(p: Prediction, row: RuntimeFeatures) -> None:
    if not isinstance(p, Prediction) or p.model != ModelIdentity():
        raise ValueError("Unexpected predictor identity")
    for field in (
        "observation_id",
        "test_run_id",
        "correlation_id",
        "voltage_reference",
        "context_status",
        "reason_codes",
    ):
        if getattr(p, field) != getattr(row, field):
            raise ValueError("Prediction lineage mismatch")
    scores = p.class_probabilities
    if set(scores) != set(_LABELS) or not isinstance(p.credibility_label, C1CredibilityLabel):
        raise ValueError("Invalid label mapping")
    values = [scores[k] for k in _LABELS]
    if any(
        isinstance(x, bool) or not isinstance(x, (float, int)) or not isfinite(x) or not 0 <= x <= 1
        for x in [*values, p.confidence]
    ):
        raise ValueError("Invalid probabilities")
    if abs(fsum(values) - 1) > 1e-6 or p.credibility_label != max(_LABELS, key=scores.__getitem__):
        raise ValueError("Invalid class decision")
    if p.confidence != scores[p.credibility_label]:
        raise ValueError("Confidence must equal the winning probability")


def _now() -> datetime:
    return datetime.now(UTC)


class AssessmentService:
    """Lazy model acquisition. Exceptions are not cached. No DB or network side effects."""

    def __init__(self, model_directory: Path, *, clock: Callable[[], datetime] = _now):
        directory = Path(model_directory).resolve()
        self._load = lru_cache(maxsize=1)(lambda: C1InferenceAdapter(directory))
        self._clock = clock

    def assess(self, request: AssessmentRequest) -> Outcome:
        """Caller must handle failure explicitly, before staging any packet receipt.

        Invalid request identity or chronology raises ValueError: there is no
        trustworthy envelope to attach an error to. Unexpected infrastructure
        errors propagate to the transaction boundary.
        """
        q = request
        if (
            not isinstance(q.assessment_context, AssessmentContext)
            or not isinstance(q.assessment_id, str)
            or not q.assessment_id.strip()
            or len(q.assessment_id) > 125
            or not isinstance(q.c4_assessment_id, str)
            or not q.c4_assessment_id.strip()
        ):
            raise ValueError("Invalid assessment envelope")
        packet = q.packet.model_copy(deep=True)
        obs = q.observation.model_copy(deep=True) if q.observation is not None else None
        if not (
            _utc(packet.observed_at)
            <= _utc(packet.received_at)
            <= _utc(q.available_at)
            <= _utc(q.as_of)
        ):
            raise ValueError("Invalid C1 chronology")
        row = None

        def stamp() -> datetime:
            generated = self._clock()
            if _utc(generated) < _utc(q.as_of):
                raise ValueError("Generation time precedes cutoff")
            return generated

        def trace() -> Trace:
            return Trace(
                q.assessment_id,
                packet.packet_id,
                q.c4_assessment_id,
                obs,
                q.available_at,
                q.as_of,
                q.assessment_context,
                row.voltage_reference if row else None,
                row.context_status if row else None,
                packet.source_origin,
                packet.test_run_id,
                packet.zone_id,
                packet.device_id,
                packet.observed_at,
                packet.received_at,
            )

        def fail(
            status: ProcessingStatus, code: str, reasons: tuple[str, ...] = ()
        ) -> AssessmentFailure:
            # Advisory only. Retry scheduling / terminal disposition belong to Core and C4.
            retryable = (
                status
                in (ProcessingStatus.MODEL_UNAVAILABLE, ProcessingStatus.DEPENDENCY_UNAVAILABLE)
                or code == "XGBOOST_PREDICT_FAILED"
            )
            error = ProcessingError(
                status=status,
                error_code=code,
                retryable=retryable,
                generated_at=stamp(),
                correlation_id=packet.correlation_id,
            )
            codes = tuple(dict.fromkeys((code, *reasons, *(row.reason_codes if row else ()))))
            return AssessmentFailure(trace(), error, codes, row.missing if row else ())

        if obs is None:
            return fail(ProcessingStatus.INSUFFICIENT_DATA, "OBSERVATION_UNAVAILABLE")
        if not any(m.sensor_instance_id == obs.sensor_instance_id for m in packet.measurements):
            return fail(ProcessingStatus.INSUFFICIENT_DATA, "MEASUREMENT_UNAVAILABLE")
        try:
            row = assemble_runtime_features(
                packet=packet,
                observation=obs,
                available_at=q.available_at,
                as_of=q.as_of,
                topology=q.topology,
                moisture_history=q.moisture_history,
                current_neighbours=q.current_neighbours,
                rain_stream=q.rain_stream,
                rainfall_history=q.rainfall_history,
                voltage_mapping=q.voltage_mapping,
                manifest=q.manifest,
            )
        except (ValueError, TypeError, OverflowError):
            return fail(ProcessingStatus.INVALID_SCHEMA, "INVALID_ASSEMBLY_INPUT")
        if not row.ready or not row.voltage_reference:
            return fail(ProcessingStatus.INSUFFICIENT_DATA, "RUNTIME_NOT_READY")
        try:
            prediction = self._load().predict(row)
        except InferenceError as exc:
            return fail(exc.status, exc.code, exc.reasons)
        generated = stamp()
        try:
            _check_prediction(prediction, row)
            assessment = C1CredibilityAssessment(
                schema_version="1.0",
                assessment_id=q.assessment_id,
                generated_at=generated,
                assessment_context=q.assessment_context,
                **prediction.assessment_fields(),
            )
        except (ValueError, TypeError, KeyError, OverflowError):
            return fail(ProcessingStatus.PROCESSING_ERROR, "INVALID_PREDICTION")
        # The frozen Core adapter creates an event only. C1.6 stages the full
        # assessment, trace and this event in the caller's existing transaction.
        event = from_c1(assessment, obs)
        return Assessed(trace(), assessment, prediction.model, event)
