"""PostgreSQL inbox transaction and lifecycle integration tests."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from components.c4_trust.inbox import (
    ClaimConflictError,
    InboxError,
    InboxRecord,
    InboxStatus,
)
from components.c4_trust.packet_envelope import PacketFormatError
from components.c4_trust.postgres_inbox import PostgresInboxStore
from components.c4_trust.postgres_worker import PostgresInboxWorker
from components.c4_trust.telemetry_adapter import TelemetryAdapterError
from shared.config.settings import get_settings
from shared.contracts.c4_trust import C4TrustAssessment
from shared.enums import C4RoutingOutcome, C4TrustLabel, SourceOrigin

NOW = datetime.now(UTC)


@pytest.fixture
def pg_connection():
    engine = create_engine(get_settings().database_url)

    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("""
                    CREATE TEMP TABLE c4_ingest_inbox (
                        staging_id TEXT PRIMARY KEY,
                        packet_id TEXT,
                        device_id TEXT,
                        zone_id TEXT,
                        raw_envelope BYTEA NOT NULL,
                        received_at TIMESTAMPTZ NOT NULL,
                        expected_device_id TEXT NOT NULL,
                        expected_zone TEXT NOT NULL,
                        source_origin TEXT NOT NULL,
                        correlation_id TEXT,
                        status TEXT NOT NULL DEFAULT 'PENDING',
                        assessment_id TEXT,
                        routing_outcome TEXT,
                        error_code TEXT,
                        error_detail TEXT,
                        attempts INTEGER NOT NULL DEFAULT 0,
                        max_attempts INTEGER NOT NULL DEFAULT 3,
                        claimed_by TEXT,
                        claimed_at TIMESTAMPTZ,
                        created_at TIMESTAMPTZ NOT NULL,
                        processed_at TIMESTAMPTZ
                    ) ON COMMIT PRESERVE ROWS
                """))

            yield connection

    finally:
        engine.dispose()


def make_record(staging_id="STAGE-1", *, max_attempts=3, received_at=NOW):
    return InboxRecord(
        staging_id=staging_id,
        raw_envelope=b"original-wire-packet",
        received_at=received_at,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        source_origin=SourceOrigin.SIMULATED,
        max_attempts=max_attempts,
    )


def test_postgres_inbox_enqueue_idempotency(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)
        record = make_record()

        assert store.enqueue(record)
        assert not store.enqueue(record)

        stored = store.get(record.staging_id)

        assert stored.raw_envelope == record.raw_envelope
        assert stored.status is InboxStatus.PENDING

        record.raw_envelope = b"different-packet"

        with pytest.raises(InboxError, match="content conflict"):
            store.enqueue(record)


def test_postgres_inbox_claim_order(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)

        store.enqueue(make_record("NEW"))
        store.enqueue(
            make_record(
                "OLD",
                received_at=NOW - timedelta(seconds=10),
            )
        )

        claimed = store.claim_next("worker-1", NOW)

        assert claimed.staging_id == "OLD"
        assert claimed.status is InboxStatus.PROCESSING
        assert claimed.attempts == 1


def test_postgres_inbox_worker_ownership(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)

        store.enqueue(make_record())
        store.claim_next("worker-1", NOW)

        with pytest.raises(ClaimConflictError):
            store.requeue("STAGE-1", "worker-2", NOW)

        store.complete(
            "STAGE-1",
            "worker-1",
            status=InboxStatus.REJECTED,
            now=NOW,
            routing_outcome="REJECT",
        )

        assert store.counts_by_status() == {"REJECTED": 1}


def test_postgres_inbox_accepted_identity_check(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)

        store.enqueue(make_record())
        store.claim_next("worker-1", NOW)

        with pytest.raises(InboxError, match="identity"):
            store.complete(
                "STAGE-1",
                "worker-1",
                status=InboxStatus.ACCEPTED,
                now=NOW,
                packet_id="PKT-1",
                device_id="WRONG-DEVICE",
                zone_id="Z01",
                assessment_id="ASSESSMENT-1",
                routing_outcome="ACCEPT",
            )

        store.complete(
            "STAGE-1",
            "worker-1",
            status=InboxStatus.ACCEPTED,
            now=NOW,
            packet_id="PKT-1",
            device_id="DEV-1",
            zone_id="Z01",
            assessment_id="ASSESSMENT-1",
            routing_outcome="ACCEPT",
        )

        assert store.get("STAGE-1").status is InboxStatus.ACCEPTED


def test_postgres_inbox_claim_rollback(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)
        store.enqueue(make_record())
        session.commit()

    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)
        store.claim_next("worker-1", NOW)
        session.rollback()

    with Session(bind=pg_connection) as session:
        record = PostgresInboxStore(session).get("STAGE-1")

        assert record.status is InboxStatus.PENDING
        assert record.attempts == 0


def test_postgres_inbox_retry_exhaustion(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)
        store.enqueue(make_record(max_attempts=2))

        store.claim_next("worker-1", NOW)
        store.requeue("STAGE-1", "worker-1", NOW)

        assert store.get("STAGE-1").status is InboxStatus.PENDING

        store.claim_next("worker-1", NOW)
        store.requeue("STAGE-1", "worker-1", NOW)

        record = store.get("STAGE-1")

        assert record.status is InboxStatus.FAILED
        assert record.error_code == "INBOX_RETRY_EXHAUSTED"
        assert store.claim_next("worker-1", NOW) is None


def test_postgres_inbox_expired_claim_recovery(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)

        store.enqueue(make_record("RETRY", max_attempts=2))
        exhausted = make_record("EXHAUSTED", max_attempts=1)
        exhausted.expected_device_id = "DEV-2"
        exhausted.expected_zone = "Z02"
        store.enqueue(exhausted)

        store.claim_next("worker-1", NOW)
        store.claim_next("worker-2", NOW)

        recovered = store.recover_expired(
            NOW + timedelta(seconds=120),
            lease_seconds=60,
        )

        assert recovered == 2
        assert store.get("RETRY").status is InboxStatus.PENDING
        assert store.get("EXHAUSTED").status is InboxStatus.FAILED


def test_postgres_inbox_blocks_invalid_initial_status(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)

        record = make_record()
        record.status = InboxStatus.ACCEPTED

        with pytest.raises(InboxError):
            store.enqueue(record)

        assert store.counts_by_status() == {}


def setup_worker_database(connection, max_attempts=3):
    with Session(bind=connection) as session:
        with session.begin():
            session.execute(text("""
                CREATE TEMP TABLE c4_worker_test_effects (
                    kind TEXT NOT NULL
                ) ON COMMIT PRESERVE ROWS
            """))

            PostgresInboxStore(session).enqueue(
                make_record(max_attempts=max_attempts)
            )


def add_test_effect(session, kind):
    session.execute(
        text("""
            INSERT INTO c4_worker_test_effects (kind)
            VALUES (:kind)
        """),
        {"kind": kind},
    )


def get_test_effects(connection):
    with Session(bind=connection) as session:
        return session.execute(
            text("SELECT kind FROM c4_worker_test_effects")
        ).scalars().all()


def make_worker_assessment(outcome):
    labels = {
        "ACCEPT": C4TrustLabel.TRUSTED,
        "QUARANTINE": C4TrustLabel.SUSPICIOUS,
        "REJECT": C4TrustLabel.UNTRUSTED,
    }

    return C4TrustAssessment(
        schema_version="1.0",
        assessment_id="ASSESSMENT-1",
        packet_id="PKT-1",
        device_id="DEV-1",
        trust_label=labels[outcome],
        mandatory_security_pass=outcome != "REJECT",
        routing_outcome=C4RoutingOutcome(outcome),
        generated_at=NOW,
    )


@pytest.mark.parametrize(
    "outcome,status",
    [
        ("ACCEPT", InboxStatus.ACCEPTED),
        ("QUARANTINE", InboxStatus.QUARANTINED),
        ("REJECT", InboxStatus.REJECTED),
    ],
)
def test_worker_transaction_completion(pg_connection, outcome, status):
    setup_worker_database(pg_connection)

    def processor(session, record):
        add_test_effect(session, outcome)
        return make_worker_assessment(outcome)

    worker = PostgresInboxWorker(
        lambda: Session(bind=pg_connection),
        processor,
        worker_id="worker-test",
    )

    result = worker.process_next(NOW)

    assert result.status is status
    assert get_test_effects(pg_connection) == [outcome]
    assert worker.process_next(NOW) is None

    with Session(bind=pg_connection) as session:
        stored = PostgresInboxStore(session).get("STAGE-1")
        assert stored.status is status


def test_worker_rolls_back_and_retries(pg_connection):
    setup_worker_database(pg_connection, max_attempts=2)

    def failing_processor(session, record):
        add_test_effect(session, "UNCOMMITTED_EFFECT")
        raise RuntimeError("Simulated processing failure")

    worker = PostgresInboxWorker(
        lambda: Session(bind=pg_connection),
        failing_processor,
        worker_id="worker-test",
    )

    first = worker.process_next(NOW)

    assert first.status is InboxStatus.PENDING
    assert get_test_effects(pg_connection) == []

    second = worker.process_next(NOW)

    assert second.status is InboxStatus.FAILED
    assert second.error_code == "INBOX_RETRY_EXHAUSTED"
    assert get_test_effects(pg_connection) == []

    with Session(bind=pg_connection) as session:
        stored = PostgresInboxStore(session).get("STAGE-1")
        assert stored.attempts == 2


def test_worker_malformed_envelope(pg_connection):
    setup_worker_database(pg_connection)

    def processor(session, record):
        add_test_effect(session, "PARTIAL_EFFECT")
        raise PacketFormatError("Malformed test packet")

    def publisher(session, record, now):
        add_test_effect(session, "MALFORMED_AUDIT")

    worker = PostgresInboxWorker(
        lambda: Session(bind=pg_connection),
        processor,
        worker_id="worker-test",
        malformed_publisher=publisher,
    )

    result = worker.process_next(NOW)

    assert result.status is InboxStatus.FAILED
    assert result.error_code == "MALFORMED_ENVELOPE"
    assert get_test_effects(pg_connection) == ["MALFORMED_AUDIT"]


def test_worker_adapter_rejection_audited(pg_connection):
    setup_worker_database(pg_connection)

    def processor(session, record):
        raise TelemetryAdapterError("Test adapter rejection")

    def publisher(session, record, now):
        add_test_effect(session, "REJECTION_AUDIT")

    worker = PostgresInboxWorker(
        lambda: Session(bind=pg_connection),
        processor,
        worker_id="worker-test",
        rejection_publisher=publisher,
    )

    result = worker.process_next(NOW)

    assert result.status is InboxStatus.REJECTED
    assert result.assessment is None
    assert get_test_effects(pg_connection) == ["REJECTION_AUDIT"]


def test_worker_rejection_publication_failure_retries(pg_connection):
    setup_worker_database(pg_connection)

    def processor(session, record):
        raise TelemetryAdapterError("Test adapter rejection")

    def failing_publisher(session, record, now):
        add_test_effect(session, "PARTIAL_AUDIT")
        raise RuntimeError("Simulated evidence failure")

    worker = PostgresInboxWorker(
        lambda: Session(bind=pg_connection),
        processor,
        worker_id="worker-test",
        rejection_publisher=failing_publisher,
    )

    result = worker.process_next(NOW)

    assert result.status is InboxStatus.PENDING
    assert get_test_effects(pg_connection) == []



def test_origin_scoped_claim(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)

        physical = make_record(
            "PHYSICAL",
            received_at=NOW - timedelta(seconds=10),
        )
        physical.expected_device_id = "DEV-PHYSICAL"
        physical.source_origin = SourceOrigin.PHYSICAL_DEMO

        simulated = make_record("SIMULATED")

        store.enqueue(physical)
        store.enqueue(simulated)

        claimed = store.claim_next(
            "research-worker",
            NOW,
            source_origin=SourceOrigin.SIMULATED,
        )

        assert claimed.staging_id == "SIMULATED"
        assert store.get("PHYSICAL").status is InboxStatus.PENDING

        assert store.claim_next(
            "research-worker",
            NOW,
            source_origin=SourceOrigin.SIMULATED,
        ) is None


def test_origin_scoped_recovery(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresInboxStore(session)

        physical = make_record("PHYSICAL")
        physical.expected_device_id = "DEV-PHYSICAL"
        physical.source_origin = SourceOrigin.PHYSICAL_DEMO

        simulated = make_record("SIMULATED")

        store.enqueue(physical)
        store.enqueue(simulated)

        old_time = NOW - timedelta(seconds=120)

        assert store.claim_next(
            "physical-worker",
            old_time,
            source_origin=SourceOrigin.PHYSICAL_DEMO,
        ).staging_id == "PHYSICAL"

        assert store.claim_next(
            "research-worker",
            old_time,
            source_origin=SourceOrigin.SIMULATED,
        ).staging_id == "SIMULATED"

        recovered = store.recover_expired(
            NOW,
            60,
            source_origin=SourceOrigin.SIMULATED,
        )

        assert recovered == 1
        assert store.get("SIMULATED").status is InboxStatus.PENDING
        assert store.get("PHYSICAL").status is InboxStatus.PROCESSING
