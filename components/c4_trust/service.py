"""C4 trust decision engine (Part 7).

Combines the deterministic gate, behavioral feature extraction, optional
behavioral model inference, and final routing into the frozen shared
``C4TrustAssessment`` contract.

Decision policy (fail closed)::

    mandatory security FAIL          -> UNTRUSTED  + REJECT
    mandatory PASS + model normal    -> TRUSTED    + ACCEPT
    mandatory PASS + model suspicious-> SUSPICIOUS + QUARANTINE
    mandatory PASS + model absent    -> SUSPICIOUS + QUARANTINE
                                      (degraded, MODEL_UNAVAILABLE)

The behavioral model can NEVER override a mandatory security failure.

``trust_score`` semantics (documented): the behavioral model's
suspicious-class probability in [0,1] — NOT a cryptographic strength
measure and NOT a calibrated trust probability. ``behavioural_score``
carries the same value per the shared contract.

Evidence: ``assess_and_publish`` converts the assessment via Core's
``apps.observability.publish.from_c4`` and stages it with
``write.append_evidence`` inside the CALLER's transaction. Publication
failure propagates — a packet whose evidence cannot be recorded must not
be silently accepted downstream.
"""

from __future__ import annotations

import math
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any, Protocol

from components.c4_trust.behavioral_decisions import (
    BehavioralDecision,
    BehavioralDecisionConflict,
    BehavioralDecisionStore,
)
from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.behavioral_input import extract_verified_features
from components.c4_trust.cryptographic_gate import (
    SECURITY_POLICY_VERSION,
    CryptographicGate,
    GateResult,
)
from components.c4_trust.freshness import RecoveryContext
from components.c4_trust.replay_guard import ReplayGuard
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import (
    AssessmentContext,
    C4RoutingOutcome,
    C4TrustLabel,
    ProcessingStatus,
    SourceOrigin,
)

TRUST_SERVICE_VERSION = "c4-service/1.0"
DEFAULT_SUSPICIOUS_THRESHOLD = 0.5
MAX_BEHAVIORAL_CACHE_ENTRIES = 4096
SCHEMA_VERSION = "1.0"


class BehavioralFeatureExtractorLike(Protocol):
    def extract(
        self,
        *,
        device_id: str,
        observed_at: datetime,
        boot_id: str | None,
        packet_size_bytes: int,
        operating_mode: str = "IDLE",
        expected_interval_seconds: float | None = None,
        rssi_dbm: float | None = None,
        snr_db: float | None = None,
        retry_count: int | None = None,
        device_health: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class BehaviorModelLike(Protocol):
    """Minimal inference interface (matches behavior_model.BehaviorModel)."""

    model_version: str

    def predict_proba_suspicious(self, vector: list[float]) -> float: ...

    def predict(self, vector: list[float], *, threshold: float = 0.5) -> str: ...


@dataclass(frozen=True)
class ServiceConfig:
    suspicious_threshold: float = DEFAULT_SUSPICIOUS_THRESHOLD
    security_policy_version: str = SECURITY_POLICY_VERSION
    service_version: str = TRUST_SERVICE_VERSION


class C4TrustService:
    """End-to-end C4 assessment service (gateway side)."""

    def __init__(
        self,
        gate: CryptographicGate,
        feature_extractor: BehavioralFeatureExtractorLike | None = None,
        *,
        model: BehaviorModelLike | None = None,
        model_preprocessor: Any | None = None,
        config: ServiceConfig | None = None,
        decision_store: BehavioralDecisionStore | None = None,
    ) -> None:
        self._gate = gate
        self._features = feature_extractor or BehavioralFeatureExtractor()
        self._model = model
        self._preprocessor = model_preprocessor
        self.config = config or ServiceConfig()
        self._decision_store = decision_store

        threshold = self.config.suspicious_threshold

        if (
            isinstance(threshold, bool)
            or not math.isfinite(threshold)
            or not 0 <= threshold <= 1
        ):
            raise ValueError("Invalid behavioral classification threshold")
        self._behavioral_cache_lock = Lock()
        self._behavioral_cache: OrderedDict[
            tuple[str, str, str],
            tuple[C4TrustService._BehavioralResult, float],
        ] = OrderedDict()

    @property
    def replay_guard(self) -> ReplayGuard:
        """The gate's replay guard, exposed so transaction-owning callers
        (e.g. the inbox worker) can snapshot/restore replay state when a
        downstream failure forces a rollback of in-memory security
        state."""
        return self._gate.replay_guard

    # -- assessment ---------------------------------------------------------

    def assess_packet(
        self,
        raw: bytes | str | dict,
        *,
        expected_device_id: str,
        expected_zone: str,
        at_time: datetime | None = None,
        recovery_context: RecoveryContext | None = None,
        operating_mode: str = "IDLE",
        expected_interval_seconds: float | None = None,
        correlation_id: str | None = None,
        test_run_id: str | None = None,
        source_origin: SourceOrigin = SourceOrigin.SIMULATED,
        packet: TelemetryPacket | None = None,
    ) -> C4TrustAssessment:
        """Assess one raw signed packet and return the shared contract."""
        assessment, _gate = self._evaluate(
            raw,
            expected_device_id=expected_device_id,
            expected_zone=expected_zone,
            at_time=at_time,
            recovery_context=recovery_context,
            operating_mode=operating_mode,
            expected_interval_seconds=expected_interval_seconds,
            correlation_id=correlation_id,
            test_run_id=test_run_id,
            source_origin=source_origin,
            packet=packet,
        )
        return assessment

    def _evaluate(
        self,
        raw: bytes | str | dict,
        *,
        expected_device_id: str,
        expected_zone: str,
        at_time: datetime | None = None,
        recovery_context: RecoveryContext | None = None,
        operating_mode: str = "IDLE",
        expected_interval_seconds: float | None = None,
        correlation_id: str | None = None,
        test_run_id: str | None = None,
        source_origin: SourceOrigin = SourceOrigin.SIMULATED,
        packet: TelemetryPacket | None = None,
    ) -> tuple[C4TrustAssessment, GateResult]:
        now = at_time or datetime.now(UTC)
        if now.tzinfo is None or now.utcoffset() is None:
            now = now.replace(tzinfo=UTC)

        gate: GateResult = self._gate.evaluate(
            raw,
            expected_device_id=expected_device_id,
            expected_zone=expected_zone,
            at_time=now,
            recovery_context=recovery_context,
        )

        packet_id = gate.packet_id or "unknown"
        device_id = gate.device_id or expected_device_id

        reason_codes: list[str] = list(gate.reason_codes)
        behavioral_score: float | None = None
        trust_score: float | None = None
        model_version: str | None = None
        processing_status = ProcessingStatus.OK

        if not gate.mandatory_security_pass:
            trust_label = C4TrustLabel.UNTRUSTED
            routing = C4RoutingOutcome.REJECT
        else:
            # Mandatory checks passed: eligible for behavioral evaluation.
            feature_result, threshold = self._evaluate_behavioral_once(
                gate,
                operating_mode=operating_mode,
                expected_interval_seconds=expected_interval_seconds,
                now=now,
            )

            if feature_result is None:
                trust_label = C4TrustLabel.SUSPICIOUS
                routing = C4RoutingOutcome.QUARANTINE
                reason_codes.append("DUPLICATE_DECISION_UNAVAILABLE")
            else:
                behavioral_score = feature_result.score
                model_version = feature_result.model_version

                if feature_result.model_unavailable:
                    trust_label = C4TrustLabel.SUSPICIOUS
                    routing = C4RoutingOutcome.QUARANTINE
                    processing_status = ProcessingStatus.MODEL_UNAVAILABLE

                    if "MODEL_UNAVAILABLE" not in reason_codes:
                        reason_codes.append("MODEL_UNAVAILABLE")

                elif behavioral_score is not None and (
                    behavioral_score >= threshold
                ):
                    trust_label = C4TrustLabel.SUSPICIOUS
                    routing = C4RoutingOutcome.QUARANTINE

                else:
                    trust_label = C4TrustLabel.TRUSTED
                    routing = C4RoutingOutcome.ACCEPT

                trust_score = behavioral_score

        assessment = C4TrustAssessment(
            schema_version=SCHEMA_VERSION,
            assessment_id=f"c4a-{uuid.uuid4().hex[:16]}",
            packet_id=packet_id,
            device_id=device_id,
            trust_label=trust_label,
            trust_score=trust_score,
            mandatory_security_pass=gate.mandatory_security_pass,
            reason_codes=reason_codes,
            behavioural_score=behavioral_score,
            routing_outcome=routing,
            model_version=model_version,
            security_policy_version=self.config.security_policy_version,
            processing_status=processing_status,
            assessment_context=AssessmentContext.RUNTIME,
            generated_at=now,
            correlation_id=correlation_id,
            test_run_id=test_run_id,
        )
        return assessment, gate

    # -- behavioral layer -----------------------------------------------------

    @dataclass(frozen=True)
    class _BehavioralResult:
        score: float | None
        model_version: str | None
        model_unavailable: bool

    def _evaluate_behavioral_once(
        self,
        gate: GateResult,
        *,
        operating_mode: str,
        expected_interval_seconds: float | None,
        now: datetime,
    ) -> tuple[C4TrustService._BehavioralResult | None, float]:
        """Avoid repeated behavioral updates for authenticated duplicates."""
        key = (
            gate.device_id or "",
            gate.packet_id or "",
            gate.payload_sha256 or "",
        )

        with self._behavioral_cache_lock:
            threshold = self.config.suspicious_threshold

            if self._decision_store is not None:
                existing = self._decision_store.load(*key)

                if gate.is_idempotent_duplicate:
                    if existing is None:
                        return None, threshold

                    return (
                        self._BehavioralResult(
                            existing.score,
                            existing.model_version,
                            existing.model_unavailable,
                        ),
                        existing.threshold,
                    )

                if existing is not None:
                    raise BehavioralDecisionConflict(
                        "Replay state and behavioral decision state disagree"
                    )

                result = self._evaluate_behavioral(
                    gate,
                    operating_mode=operating_mode,
                    expected_interval_seconds=expected_interval_seconds,
                    now=now,
                )

                self._decision_store.save(
                    *key,
                    BehavioralDecision(
                        score=result.score,
                        model_version=result.model_version,
                        model_unavailable=result.model_unavailable,
                        threshold=threshold,
                    ),
                )

                return result, threshold

            if gate.is_idempotent_duplicate:
                cached = self._behavioral_cache.get(key)

                if cached is None:
                    return None, threshold

                self._behavioral_cache.move_to_end(key)
                return cached

            result = self._evaluate_behavioral(
                gate,
                operating_mode=operating_mode,
                expected_interval_seconds=expected_interval_seconds,
                now=now,
            )

            self._behavioral_cache[key] = (result, threshold)
            self._behavioral_cache.move_to_end(key)

            while len(self._behavioral_cache) > MAX_BEHAVIORAL_CACHE_ENTRIES:
                self._behavioral_cache.popitem(last=False)

            return result, threshold

    def _evaluate_behavioral(
        self,
        gate: GateResult,
        *,
        operating_mode: str,
        expected_interval_seconds: float | None,
        now: datetime,
    ) -> C4TrustService._BehavioralResult:
        if self._model is None or self._preprocessor is None:
            return self._BehavioralResult(None, None, True)
        try:
            features = extract_verified_features(
                gate,
                self._features.extract,
                operating_mode=operating_mode,
                expected_interval_seconds=expected_interval_seconds,
            )
        except Exception:
            # Persistent feature storage failures must reach the caller
            # so the entire packet transaction can be rolled back.
            if self._decision_store is not None:
                raise
            return self._BehavioralResult(None, None, True)

        try:
            vector = self._preprocessor.transform(features)
            probability = self._model.predict_proba_suspicious(vector)

            if isinstance(probability, bool):
                return self._BehavioralResult(None, None, True)

            prob = float(probability)

            if not math.isfinite(prob) or not 0 <= prob <= 1:
                return self._BehavioralResult(None, None, True)

            return self._BehavioralResult(
                prob, getattr(self._model, "model_version", None), False
            )
        except Exception:
            # Fail closed: behavioral failure degrades to quarantine, never
            # to trust.
            return self._BehavioralResult(None, None, True)

    # -- evidence publication -------------------------------------------------

    def assess_and_publish(
        self,
        raw: bytes | str | dict,
        *,
        packet: TelemetryPacket,
        session: Any,
        expected_device_id: str,
        expected_zone: str,
        at_time: datetime | None = None,
        recovery_context: RecoveryContext | None = None,
        operating_mode: str = "IDLE",
        expected_interval_seconds: float | None = None,
        correlation_id: str | None = None,
        test_run_id: str | None = None,
        publisher: Callable[..., Any] | None = None,
    ) -> C4TrustAssessment:
        """Assess a packet and stage its evidence event in the caller's
        transaction. Publication errors propagate (fail closed).

        ``publisher`` receives ``(event, packet, session)`` where
        ``event`` is the validated ``EvidenceEvent`` built by
        :func:`components.c4_trust.evidence.c4_security_event`.
        """
        assessment, gate = self._evaluate(
            raw,
            expected_device_id=expected_device_id,
            expected_zone=expected_zone,
            at_time=at_time,
            recovery_context=recovery_context,
            operating_mode=operating_mode,
            expected_interval_seconds=expected_interval_seconds,
            correlation_id=correlation_id or packet.correlation_id,
            test_run_id=test_run_id or packet.test_run_id,
            source_origin=packet.source_origin,
            packet=packet,
        )
        from components.c4_trust.evidence import c4_security_event

        event = c4_security_event(assessment, gate, packet)
        if publisher is None:
            from apps.observability.write import append_evidence

            def publisher(event, packet, session):
                append_evidence(session, event)

        publisher(event, packet, session)
        return assessment
