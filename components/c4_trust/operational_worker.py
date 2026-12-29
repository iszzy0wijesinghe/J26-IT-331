"""Operational C4 trust runtime: promoted model + origin allowlist.

Mirrors ``research_worker`` but for a champion that passed the
triple-gated ``load_operational_runtime_model`` promotion check. The
processor enforces the model's origin allowlist per record BEFORE
assessment: a record whose ``source_origin`` the model was not cleared
for fails closed (the worker marks it FAILED, never silently trusts).

This module does not create models, approve promotions or bypass the
mandatory cryptographic gate — it only wires the verified artifacts
into the existing Postgres pipeline.
"""

from __future__ import annotations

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
from components.c4_trust.runtime_model import (
    OperationalRuntimeModel,
    load_operational_runtime_model,
)
from components.c4_trust.service import ServiceConfig
from shared.contracts.c4_trust import C4TrustAssessment
from shared.enums import SourceOrigin


def build_operational_processor(
    ca_certificate: x509.Certificate,
    *,
    context_resolver: ContextResolver,
    model_directory: Path,
    expected_bundle_sha256: str,
    allowed_origins: set[SourceOrigin] | frozenset[SourceOrigin],
    feature_window_size: int = 20,
) -> tuple[PacketProcessor, OperationalRuntimeModel]:
    """Load a promoted model and build the origin-restricted processor.

    Returns ``(processor, runtime_model)`` so callers can inspect the
    enrolled bundle fingerprint and allowlist.
    """
    runtime = load_operational_runtime_model(
        model_directory,
        expected_bundle_sha256=expected_bundle_sha256,
        allowed_origins=allowed_origins,
    )

    processor = PostgresC4PacketProcessor(
        ca_certificate,
        context_resolver=context_resolver,
        model=runtime,
        model_preprocessor=runtime.preprocessor,
        config=ServiceConfig(
            suspicious_threshold=runtime.threshold,
        ),
        feature_window_size=feature_window_size,
    )

    def process(
        session: Session,
        record: InboxRecord,
    ) -> C4TrustAssessment:
        if (
            not isinstance(record.source_origin, SourceOrigin)
            or not runtime.allows_origin(record.source_origin)
        ):
            raise ValueError(
                "Operational model origin not in deployment allowlist"
            )

        return processor(session, record)

    return process, runtime


def build_operational_worker(
    session_factory: Callable[[], Session],
    ca_certificate: x509.Certificate,
    *,
    context_resolver: ContextResolver,
    model_directory: Path,
    expected_bundle_sha256: str,
    allowed_origins: set[SourceOrigin] | frozenset[SourceOrigin],
    worker_id: str,
    feature_window_size: int = 20,
) -> tuple[PostgresInboxWorker, OperationalRuntimeModel]:
    """Build an origin-allowlisted PostgreSQL operational worker.

    The worker claims records of ALL origins (``source_origin=None``);
    per-record enforcement happens inside the processor so a disallowed
    origin fails that record closed without blocking others.
    """
    processor, runtime = build_operational_processor(
        ca_certificate,
        context_resolver=context_resolver,
        model_directory=model_directory,
        expected_bundle_sha256=expected_bundle_sha256,
        allowed_origins=allowed_origins,
        feature_window_size=feature_window_size,
    )

    worker = PostgresInboxWorker(
        session_factory,
        processor,
        worker_id=worker_id,
        source_origin=None,
    )

    return worker, runtime
