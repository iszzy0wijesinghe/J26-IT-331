"""Simulation-only C4 research model runtime integration."""

from collections.abc import Callable
from pathlib import Path

from cryptography import x509
from sqlalchemy.orm import Session

from components.c4_trust.inbox import InboxRecord
from components.c4_trust.postgres_processor import (
    ContextResolver,
    PostgresC4PacketProcessor,
)
from components.c4_trust.postgres_worker import (
    PacketProcessor,
    PostgresInboxWorker,
)
from components.c4_trust.runtime_model import load_research_runtime_model
from components.c4_trust.service import ServiceConfig
from shared.contracts.c4_trust import C4TrustAssessment
from shared.enums import SourceOrigin


def build_research_processor(
    ca_certificate: x509.Certificate,
    *,
    context_resolver: ContextResolver,
    model_directory: Path,
    expected_bundle_sha256: str,
) -> PacketProcessor:
    """Load a verified model before allowing simulated processing."""

    runtime = load_research_runtime_model(
        model_directory,
        expected_bundle_sha256=expected_bundle_sha256,
    )

    processor = PostgresC4PacketProcessor(
        ca_certificate,
        context_resolver=context_resolver,
        model=runtime,
        model_preprocessor=runtime.preprocessor,
        config=ServiceConfig(
            suspicious_threshold=runtime.threshold,
        ),
        feature_window_size=20,
    )

    def process(
        session: Session,
        record: InboxRecord,
    ) -> C4TrustAssessment:
        if (
            record.source_origin is not SourceOrigin.SIMULATED
            or not runtime.allows_origin(record.source_origin)
        ):
            raise ValueError(
                "Research model requires SIMULATED telemetry"
            )

        return processor(session, record)

    return process


def build_research_worker(
    session_factory: Callable[[], Session],
    ca_certificate: x509.Certificate,
    *,
    context_resolver: ContextResolver,
    model_directory: Path,
    expected_bundle_sha256: str,
    worker_id: str,
) -> PostgresInboxWorker:
    """Build an origin-restricted PostgreSQL research worker."""

    processor = build_research_processor(
        ca_certificate,
        context_resolver=context_resolver,
        model_directory=model_directory,
        expected_bundle_sha256=expected_bundle_sha256,
    )

    return PostgresInboxWorker(
        session_factory,
        processor,
        worker_id=worker_id,
        source_origin=SourceOrigin.SIMULATED,
    )
