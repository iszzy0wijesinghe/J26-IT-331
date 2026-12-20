"""Local C4 runtime with a verified simulation-only model."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text

from components.c4_trust.behavioral_features import MODE_INTERVALS_SECONDS
from components.c4_trust.postgres_inbox import PostgresInboxStore
from components.c4_trust.postgres_processor import PacketProcessingContext
from components.c4_trust.postgres_worker import PostgresInboxWorker
from components.c4_trust.research_device import (
    ResearchDevice,
    registered_research_device,
)
from components.c4_trust.research_session import (
    SessionFactory,
    build_research_session_factory,
    open_research_engine,
)
from components.c4_trust.research_worker import build_research_worker
from components.c4_trust.runtime_model import (
    ResearchRuntimeModel,
    load_research_runtime_model,
)

RESEARCH_LOCK_ID = 26041204


@dataclass(frozen=True)
class ResearchRuntime:
    device: ResearchDevice
    model: ResearchRuntimeModel
    worker: PostgresInboxWorker
    session_factory: SessionFactory


@contextmanager
def running_research_runtime(
    model_directory: Path,
    *,
    expected_bundle_sha256: str,
    operating_mode: str = "EMERGENCY",
) -> Iterator[ResearchRuntime]:

    if operating_mode not in MODE_INTERVALS_SECONDS:
        raise ValueError("Invalid research operating mode")

    model = load_research_runtime_model(
        model_directory,
        expected_bundle_sha256=expected_bundle_sha256,
    )

    engine = open_research_engine()

    try:
        factory = build_research_session_factory(engine)

        with engine.connect() as lock_connection:
            acquired = lock_connection.execute(
                text("""
                    SELECT pg_try_advisory_lock(
                        CAST(:key AS BIGINT)
                    )
                """),
                {"key": RESEARCH_LOCK_ID},
            ).scalar_one()

            lock_connection.commit()

            if not acquired:
                raise RuntimeError(
                    "Another C4 research runtime is already active"
                )

            with factory() as session:
                counts = PostgresInboxStore(
                    session
                ).counts_by_status()

                if (
                    counts.get("PENDING", 0)
                    or counts.get("PROCESSING", 0)
                ):
                    raise RuntimeError(
                        "Unfinished research packets require review"
                    )

            with registered_research_device(factory) as device:

                worker = build_research_worker(
                    factory,
                    device.ca_certificate,
                    context_resolver=lambda session, record: (
                        PacketProcessingContext(
                            operating_mode=operating_mode,
                            expected_interval_seconds=(
                                MODE_INTERVALS_SECONDS[operating_mode]
                            ),
                        )
                    ),
                    model_directory=model_directory,
                    expected_bundle_sha256=expected_bundle_sha256,
                    worker_id="c4-local-research-worker",
                )

                yield ResearchRuntime(
                    device=device,
                    model=model,
                    worker=worker,
                    session_factory=factory,
                )

    finally:
        engine.dispose()
