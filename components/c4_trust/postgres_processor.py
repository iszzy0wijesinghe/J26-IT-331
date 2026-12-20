"""Complete transaction-bound PostgreSQL C4 packet processor."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cryptography import x509
from sqlalchemy.orm import Session

from components.c4_trust.behavioral_features import MODE_INTERVALS_SECONDS
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import (
    FreshnessChecker,
    FreshnessPolicy,
    RecoveryContext,
)
from components.c4_trust.inbox import InboxRecord
from components.c4_trust.ingest import ingest_signed_packet
from components.c4_trust.postgres_accepted import PostgresAcceptedTelemetrySink
from components.c4_trust.postgres_behavioral import (
    PostgresBehavioralFeatureExtractor,
)
from components.c4_trust.postgres_behavioral_decisions import (
    PostgresBehavioralDecisionStore,
)
from components.c4_trust.postgres_registry import PostgresDeviceRegistry
from components.c4_trust.postgres_replay import PostgresReplayGuard
from components.c4_trust.service import (
    BehaviorModelLike,
    C4TrustService,
    ServiceConfig,
)
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.contracts.c4_trust import C4TrustAssessment


@dataclass(frozen=True)
class PacketProcessingContext:
    """Server-authorized sampling and recovery context."""

    operating_mode: str
    expected_interval_seconds: float | None = None
    recovery_context: RecoveryContext | None = None

    def __post_init__(self) -> None:
        if self.operating_mode not in MODE_INTERVALS_SECONDS:
            raise ValueError("Unsupported operating mode")

        interval = self.expected_interval_seconds

        if interval is not None and (
            isinstance(interval, bool)
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise ValueError("Invalid expected reporting interval")


ContextResolver = Callable[
    [Session, InboxRecord],
    PacketProcessingContext,
]


class PostgresC4PacketProcessor:
    """Assemble C4 security services inside the worker's transaction."""

    def __init__(
        self,
        ca_certificate: x509.Certificate,
        *,
        context_resolver: ContextResolver,
        model: BehaviorModelLike | None = None,
        model_preprocessor: Any | None = None,
        config: ServiceConfig | None = None,
        freshness_policy: FreshnessPolicy | None = None,
        feature_window_size: int = 20,
        publisher: Callable[..., Any] | None = None,
    ) -> None:
        if not 1 <= feature_window_size <= 64:
            raise ValueError("Invalid behavioral window size")

        self._ca_certificate = ca_certificate
        self._context_resolver = context_resolver
        self._model = model
        self._preprocessor = model_preprocessor
        self._config = config or ServiceConfig()
        self._freshness_policy = freshness_policy or FreshnessPolicy()
        self._window_size = feature_window_size
        self._publisher = publisher

    def __call__(
        self,
        session: Session,
        record: InboxRecord,
    ) -> C4TrustAssessment:

        if not session.in_transaction():
            raise RuntimeError("An active database transaction is required")

        if record.received_at.utcoffset() is None:
            raise ValueError("Inbox receipt timestamp must be timezone-aware")

        context = self._context_resolver(session, record)

        if not isinstance(context, PacketProcessingContext):
            raise ValueError("Invalid server-authorized processing context")

        registry = PostgresDeviceRegistry(session)

        validator = CertificateValidator(
            self._ca_certificate,
            registry,
        )

        verifier = SignatureVerifier(
            validator,
            registry,
        )

        gate = CryptographicGate(
            verifier,
            freshness_checker=FreshnessChecker(
                self._freshness_policy,
            ),
            replay_guard=PostgresReplayGuard(session),
        )

        service = C4TrustService(
            gate,
            PostgresBehavioralFeatureExtractor(
                session,
                window_size=self._window_size,
            ),
            model=self._model,
            model_preprocessor=self._preprocessor,
            config=self._config,
            decision_store=PostgresBehavioralDecisionStore(session),
        )

        return ingest_signed_packet(
            service,
            record.raw_envelope,
            session=session,
            received_at=record.received_at,
            source_origin=record.source_origin,
            expected_device_id=record.expected_device_id,
            expected_zone=record.expected_zone,
            at_time=record.received_at,
            recovery_context=context.recovery_context,
            operating_mode=context.operating_mode,
            expected_interval_seconds=context.expected_interval_seconds,
            correlation_id=record.correlation_id,
            downstream=PostgresAcceptedTelemetrySink(),
            publisher=self._publisher,
        )
