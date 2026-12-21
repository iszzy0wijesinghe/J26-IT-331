"""End-to-end PostgreSQL C4 processor integration tests."""

import hashlib
import json
import re
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.c1_handoff import PostgresC1HandoffWorker
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.inbox import InboxRecord, InboxStatus
from components.c4_trust.ingest_api import (
    IngestBinding,
    build_c4_ingest_router,
)
from components.c4_trust.packet_envelope import MAX_ENVELOPE_BYTES
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.postgres_inbox import PostgresInboxStore
from components.c4_trust.postgres_monitoring import PostgresC4Monitoring
from components.c4_trust.postgres_processor import (
    PacketProcessingContext,
    PostgresC4PacketProcessor,
)
from components.c4_trust.postgres_replay import PostgresReplayGuard
from components.c4_trust.postgres_worker import PostgresInboxWorker
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import certificate_fingerprint
from components.c4_trust.replay_guard import ReplayStatus
from components.c4_trust.service import ServiceConfig
from database.evidence_models import ComponentEvidenceRecord
from shared.config.settings import get_settings
from shared.enums import C4RoutingOutcome, SourceOrigin

TEMP_SCHEMAS = (
    """
    CREATE TEMP TABLE c4_devices (
        device_id VARCHAR(128) PRIMARY KEY,
        zone_id VARCHAR(128) NOT NULL,
        enabled BOOLEAN NOT NULL,
        registered_at TIMESTAMPTZ DEFAULT now(),
        disabled_at TIMESTAMPTZ
    ) ON COMMIT PRESERVE ROWS
    """,
    """
    CREATE TEMP TABLE c4_device_certificates (
        certificate_id VARCHAR(80) PRIMARY KEY,
        device_id VARCHAR(128) NOT NULL,
        serial_number NUMERIC(48, 0) NOT NULL,
        fingerprint_sha256 CHAR(64) NOT NULL UNIQUE,
        subject_device_id VARCHAR(128) NOT NULL,
        status VARCHAR(16) NOT NULL,
        not_before TIMESTAMPTZ NOT NULL,
        not_after TIMESTAMPTZ NOT NULL,
        public_key_sha256 CHAR(64) NOT NULL,
        certificate_pem TEXT,
        issued_at TIMESTAMPTZ DEFAULT now(),
        revocation_reason VARCHAR(256),
        revoked_at TIMESTAMPTZ,
        superseded_at TIMESTAMPTZ
    ) ON COMMIT PRESERVE ROWS
    """,
    """
    CREATE TEMP TABLE c4_replay_packets (
        device_id VARCHAR(128) NOT NULL,
        packet_id VARCHAR(256) NOT NULL,
        payload_sha256 CHAR(64) NOT NULL,
        sequence_no NUMERIC(20, 0),
        boot_id VARCHAR(128),
        first_seen_at TIMESTAMPTZ DEFAULT now(),
        PRIMARY KEY (device_id, packet_id)
    ) ON COMMIT PRESERVE ROWS
    """,
    """
    CREATE TEMP TABLE c4_replay_sessions (
        device_id VARCHAR(128) NOT NULL,
        boot_id VARCHAR(128) NOT NULL,
        last_sequence_no NUMERIC(20, 0) NOT NULL,
        last_packet_id VARCHAR(256),
        updated_at TIMESTAMPTZ DEFAULT now(),
        PRIMARY KEY (device_id, boot_id)
    ) ON COMMIT PRESERVE ROWS
    """,
    """
    CREATE TEMP TABLE c4_behavioral_state (
        device_id TEXT PRIMARY KEY,
        state JSONB NOT NULL,
        updated_at TIMESTAMPTZ DEFAULT now()
    ) ON COMMIT PRESERVE ROWS
    """,
    """
    CREATE TEMP TABLE c4_behavioral_decisions (
        device_id VARCHAR(128) NOT NULL,
        packet_id VARCHAR(256) NOT NULL,
        payload_sha256 CHAR(64) NOT NULL,
        score DOUBLE PRECISION,
        model_version TEXT,
        model_unavailable BOOLEAN NOT NULL,
        threshold DOUBLE PRECISION NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now(),
        PRIMARY KEY (device_id, packet_id),
        CHECK (threshold BETWEEN 0 AND 1),
        CHECK (
            (model_unavailable AND score IS NULL)
            OR
            (
                NOT model_unavailable
                AND score IS NOT NULL
                AND score BETWEEN 0 AND 1
            )
        )
    ) ON COMMIT PRESERVE ROWS
    """,
    """
    CREATE TEMP TABLE c4_accepted_telemetry (
        observation_id TEXT PRIMARY KEY,
        packet_id TEXT UNIQUE NOT NULL,
        device_id TEXT NOT NULL,
        zone_id TEXT NOT NULL,
        received_at TIMESTAMPTZ NOT NULL,
        telemetry_data JSONB NOT NULL,
        c4_assessment_id TEXT NOT NULL,
        c4_outcome TEXT CHECK (c4_outcome = 'ACCEPT'),
        source_origin TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL
    ) ON COMMIT PRESERVE ROWS
    """,
    """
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
    """,
)


EFFECT_TABLES = (
    "c4_replay_packets",
    "c4_replay_sessions",
    "c4_behavioral_state",
    "c4_behavioral_decisions",
    "c4_accepted_telemetry",
    "component_evidence_events",
)


class StubModel:
    model_version = "integration-stub/1.0"

    def __init__(self, probability):
        self.probability = probability
        self.calls = 0

    def predict_proba_suspicious(self, vector):
        self.calls += 1
        return self.probability

    def predict(self, vector, *, threshold=0.5):
        return (
            "SUSPICIOUS"
            if self.probability >= threshold
            else "TRUSTED"
        )


@pytest.fixture
def world():
    engine = create_engine(get_settings().database_url)

    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-1")

    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, "DEV-1")
    cert = ca.issue_device_certificate(csr, "DEV-1").certificate

    sim = DeviceSimulator("DEV-1", "Z01", key, cert)
    fingerprint = certificate_fingerprint(cert)

    public_key = cert.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    now = datetime.now(UTC) + timedelta(seconds=2)

    try:
        with engine.connect() as connection:
            with connection.begin():
                for ddl in TEMP_SCHEMAS:
                    connection.execute(text(ddl))

                evidence_table = ComponentEvidenceRecord.__table__

                assert evidence_table.name == "component_evidence_events"
                assert evidence_table.schema is None

                ddl = str(
                    CreateTable(evidence_table).compile(
                        dialect=connection.dialect
                    )
                )

                assert ddl.count("CREATE TABLE ") == 1
                assert "nextval(" not in ddl.lower()

                connection.exec_driver_sql(
                    ddl.replace(
                        "CREATE TABLE ",
                        "CREATE TEMP TABLE ",
                        1,
                    )
                )

                # Confirm every destination resolves to a temporary table.
                for name in (
                    *EFFECT_TABLES,
                    "c4_devices",
                    "c4_device_certificates",
                    "c4_ingest_inbox",
                ):
                    is_temporary = connection.execute(
                        text("""
                            SELECT to_regclass(:name)
                                = to_regclass(:qualified)
                        """),
                        {
                            "name": name,
                            "qualified": f"pg_temp.{name}",
                        },
                    ).scalar_one()

                    assert is_temporary is True, name

                connection.execute(text("""
                    INSERT INTO c4_devices (
                        device_id, zone_id, enabled
                    )
                    VALUES ('DEV-1', 'Z01', TRUE)
                """))

                connection.execute(
                    text("""
                        INSERT INTO c4_device_certificates (
                            certificate_id,
                            device_id,
                            serial_number,
                            fingerprint_sha256,
                            subject_device_id,
                            status,
                            not_before,
                            not_after,
                            public_key_sha256,
                            certificate_pem
                        )
                        VALUES (
                            :cert_id,
                            'DEV-1',
                            :serial,
                            :fingerprint,
                            'DEV-1',
                            'ACTIVE',
                            :not_before,
                            :not_after,
                            :public_key_hash,
                            :pem
                        )
                    """),
                    {
                        "cert_id": f"sha256:{fingerprint}",
                        "serial": cert.serial_number,
                        "fingerprint": fingerprint,
                        "not_before": cert.not_valid_before_utc,
                        "not_after": cert.not_valid_after_utc,
                        "public_key_hash": hashlib.sha256(
                            public_key
                        ).hexdigest(),
                        "pem": cert.public_bytes(
                            serialization.Encoding.PEM
                        ).decode("ascii"),
                    },
                )

            yield connection, ca, sim, now

    finally:
        engine.dispose()


def make_processor(world, probability=0.1, threshold=0.5):
    _, ca, _, now = world

    model = None
    preprocessor = None

    if probability is not None:
        model = StubModel(probability)

        features = BehavioralFeatureExtractor().extract(
            device_id="DEV-1",
            observed_at=now,
            boot_id="TRAIN",
            packet_size_bytes=100,
        )

        preprocessor = FeaturePreprocessor().fit([features])

    processor = PostgresC4PacketProcessor(
        ca.certificate,
        context_resolver=lambda session, record: PacketProcessingContext(
            operating_mode="IDLE",
            expected_interval_seconds=300,
        ),
        model=model,
        model_preprocessor=preprocessor,
        config=ServiceConfig(suspicious_threshold=threshold),
    )

    return processor, model


def make_raw(world):
    _, _, sim, now = world

    return json.dumps(
        sim.sign_telemetry(
            packet_id="PKT-1",
            sequence_no=1,
            observed_at=now - timedelta(seconds=1),
        ).envelope
    ).encode()


def stage(world, raw, staging_id="STAGE-1"):
    connection, _, _, now = world

    record = InboxRecord(
        staging_id=staging_id,
        raw_envelope=raw,
        received_at=now,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        source_origin=SourceOrigin.SIMULATED,
        correlation_id="integration-c4",
    )

    with Session(bind=connection) as session:
        assert PostgresInboxStore(session).enqueue(record)
        session.commit()


def worker(world, processor):
    connection, _, _, _ = world

    return PostgresInboxWorker(
        lambda: Session(bind=connection),
        processor,
        worker_id="integration-worker",
    )


def counts(world):
    connection, _, _, _ = world

    with Session(bind=connection) as session:
        return {
            name: session.execute(
                text(f"SELECT count(*) FROM pg_temp.{name}")
            ).scalar_one()
            for name in EFFECT_TABLES
        }


def test_processor_accepts_and_persists_all_state(world):
    processor, model = make_processor(world)

    stage(world, make_raw(world))

    result = worker(world, processor).process_next(
        now=world[3],
    )

    assert result.status is InboxStatus.ACCEPTED
    assert result.assessment.routing_outcome is C4RoutingOutcome.ACCEPT
    assert model.calls == 1
    assert all(value == 1 for value in counts(world).values())


def test_processor_duplicate_survives_new_instance(world):
    raw = make_raw(world)
    processor, first_model = make_processor(world)

    stage(world, raw)

    first = worker(world, processor).process_next(
        now=world[3],
    )

    assert first.status is InboxStatus.ACCEPTED

    restarted, second_model = make_processor(
        world,
        probability=0.99,
        threshold=0.05,
    )

    stage(world, raw, "STAGE-2")

    second = worker(world, restarted).process_next(
        now=world[3],
    )

    assert second.status is InboxStatus.ACCEPTED
    assert second.assessment.behavioural_score == pytest.approx(0.1)
    assert "DUPLICATE_RETRANSMISSION" in second.assessment.reason_codes
    assert first_model.calls == 1
    assert second_model.calls == 0

    stored = counts(world)

    assert stored["c4_accepted_telemetry"] == 1
    assert stored["c4_behavioral_decisions"] == 1
    assert stored["c4_replay_packets"] == 1
    assert stored["component_evidence_events"] == 2


def test_processor_quarantines_suspicious_behavior(world):
    processor, _ = make_processor(world, probability=0.9)

    stage(world, make_raw(world))

    result = worker(world, processor).process_next(
        now=world[3],
    )

    assert result.status is InboxStatus.QUARANTINED

    stored = counts(world)

    assert stored["c4_accepted_telemetry"] == 0
    assert stored["c4_behavioral_decisions"] == 1
    assert stored["component_evidence_events"] == 1


def test_processor_rejects_modified_signed_packet(world):
    processor, model = make_processor(world)

    packet = json.loads(make_raw(world))
    packet["signed_fields"]["sequence_no"] += 1

    stage(world, json.dumps(packet).encode())

    result = worker(world, processor).process_next(
        now=world[3],
    )

    assert result.status is InboxStatus.REJECTED
    assert "SIGNATURE_INVALID" in result.assessment.reason_codes
    assert model.calls == 0

    stored = counts(world)

    assert stored["c4_accepted_telemetry"] == 0
    assert stored["c4_behavioral_decisions"] == 0
    assert stored["c4_behavioral_state"] == 0
    assert stored["c4_replay_packets"] == 0
    assert stored["component_evidence_events"] == 1


def test_processor_model_unavailable_quarantines(world):
    processor, _ = make_processor(world, probability=None)

    stage(world, make_raw(world))

    result = worker(world, processor).process_next(
        now=world[3],
    )

    assert result.status is InboxStatus.QUARANTINED
    assert "MODEL_UNAVAILABLE" in result.assessment.reason_codes

    stored = counts(world)

    assert stored["c4_accepted_telemetry"] == 0
    assert stored["c4_behavioral_decisions"] == 1
    assert stored["component_evidence_events"] == 1


@pytest.mark.parametrize(
    "blocked_table",
    [
        "component_evidence_events",
        "c4_accepted_telemetry",
    ],
)
def test_processor_rolls_back_and_retries(world, blocked_table):
    connection, _, _, now = world
    processor, model = make_processor(world)

    stage(world, make_raw(world))

    with connection.begin():
        connection.execute(
            text(
                f"ALTER TABLE pg_temp.{blocked_table} "
                "ADD CONSTRAINT c4_test_block_write CHECK (FALSE)"
            )
        )

    runner = worker(world, processor)

    failed = runner.process_next(now=now)

    assert failed.status is InboxStatus.PENDING
    assert failed.error_code == "PROCESSING_RETRY"
    assert all(value == 0 for value in counts(world).values())

    with connection.begin():
        connection.execute(
            text(
                f"ALTER TABLE pg_temp.{blocked_table} "
                "DROP CONSTRAINT c4_test_block_write"
            )
        )

    retried = runner.process_next(
        now=now + timedelta(seconds=1),
    )

    assert retried.status is InboxStatus.ACCEPTED
    assert all(value == 1 for value in counts(world).values())
    assert model.calls == 2


def test_processor_duplicate_cannot_bypass_revocation(world):
    connection, _, _, now = world
    raw = make_raw(world)
    processor, model = make_processor(world)

    stage(world, raw)

    accepted = worker(world, processor).process_next(now=now)

    assert accepted.status is InboxStatus.ACCEPTED

    with connection.begin():
        connection.execute(text("""
            UPDATE pg_temp.c4_device_certificates
            SET status = 'REVOKED',
                revoked_at = now(),
                revocation_reason = 'Integration test'
            WHERE device_id = 'DEV-1'
        """))

    stage(world, raw, "STAGE-2")

    rejected = worker(world, processor).process_next(
        now=now + timedelta(seconds=1),
    )

    assert rejected.status is InboxStatus.REJECTED
    assert "CERTIFICATE_REVOKED" in rejected.assessment.reason_codes
    assert model.calls == 1
    assert counts(world)["c4_accepted_telemetry"] == 1


@pytest.fixture
def concurrent_connections():
    """Two independent connections in an isolated test-only schema."""
    engine = create_engine(get_settings().database_url)
    schema = f"c4_test_{uuid.uuid4().hex}"
    created = False

    required = {
        "c4_devices",
        "c4_ingest_inbox",
        "c4_replay_packets",
        "c4_replay_sessions",
    }

    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f'CREATE SCHEMA "{schema}"'
            )

        created = True

        with engine.connect() as first, engine.connect() as second:
            for connection in (first, second):
                connection.exec_driver_sql(
                    f'SET search_path TO "{schema}", pg_catalog'
                )
                assert connection.execute(
                    text("SELECT current_schema()")
                ).scalar_one() == schema

                connection.commit()

            with first.begin():
                found = set()

                for ddl in TEMP_SCHEMAS:
                    match = re.match(
                        r"\s*CREATE TEMP TABLE\s+(\w+)",
                        ddl,
                        flags=re.IGNORECASE,
                    )

                    if not match or match.group(1) not in required:
                        continue

                    name = match.group(1)

                    statement = re.sub(
                        r"CREATE TEMP TABLE",
                        "CREATE TABLE",
                        ddl,
                        count=1,
                        flags=re.IGNORECASE,
                    )

                    statement = re.sub(
                        r"ON COMMIT PRESERVE ROWS",
                        "",
                        statement,
                        flags=re.IGNORECASE,
                    )

                    first.execute(text(statement))
                    found.add(name)

                assert found == required

                first.execute(text("""
                    INSERT INTO c4_devices (
                        device_id, zone_id, enabled
                    )
                    VALUES
                        ('DEV-1', 'Z01', TRUE),
                        ('DEV-2', 'Z02', TRUE)
                """))

            yield first, second

    finally:
        try:
            if created:
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        f'DROP SCHEMA "{schema}" CASCADE'
                    )
        finally:
            engine.dispose()


def test_concurrent_inbox_claim_skips_locked_packet(
    concurrent_connections,
):
    first, second = concurrent_connections
    now = datetime.now(UTC)

    with Session(bind=first) as session:
        store = PostgresInboxStore(session)

        for number in (1, 2, 3):
            record = InboxRecord(
                staging_id=f"STAGE-{number}",
                raw_envelope=b"test-concurrency",
                received_at=now + timedelta(seconds=number),
                expected_device_id="DEV-2" if number == 3 else "DEV-1",
                expected_zone="Z02" if number == 3 else "Z01",
                source_origin=SourceOrigin.SIMULATED,
            )

            assert store.enqueue(record)

        session.commit()

    with Session(bind=first) as session_a:
        with Session(bind=second) as session_b:
            session_b.execute(
                text("SET LOCAL lock_timeout = '2s'")
            )

            claimed_a = PostgresInboxStore(session_a).claim_next(
                "worker-A",
                now + timedelta(seconds=5),
            )

            # Session A still holds its database lock.
            claimed_b = PostgresInboxStore(session_b).claim_next(
                "worker-B",
                now + timedelta(seconds=5),
            )

            assert claimed_a is not None
            assert claimed_b is not None
            assert claimed_a.staging_id == "STAGE-1"
            assert claimed_b.staging_id == "STAGE-3"

            assert PostgresInboxStore(session_b).claim_next(
                "worker-C", now + timedelta(seconds=5)
            ) is None

            session_b.commit()
            session_a.commit()

    # A committed PROCESSING record must also block its device.
    with Session(bind=second) as session:
        assert PostgresInboxStore(session).claim_next(
            "worker-C", now + timedelta(seconds=5)
        ) is None
        session.commit()

    # Processing may resume when the earlier packet is terminal.
    with Session(bind=first) as session:
        PostgresInboxStore(session).complete(
            "STAGE-1",
            "worker-A",
            status=InboxStatus.REJECTED,
            now=now + timedelta(seconds=5),
            routing_outcome="REJECT",
        )
        session.commit()

    with Session(bind=second) as session:
        next_record = PostgresInboxStore(session).claim_next(
            "worker-C", now + timedelta(seconds=6)
        )
        assert next_record is not None
        assert next_record.staging_id == "STAGE-2"
        session.commit()


def test_concurrent_replay_serializes_same_device(
    concurrent_connections,
):
    first, second = concurrent_connections

    with Session(bind=first) as session_a:
        with Session(bind=second) as session_b:
            result_a = PostgresReplayGuard(session_a).evaluate(
                device_id="DEV-1",
                boot_id="BOOT-1",
                sequence_no=1,
                packet_id="P1",
                payload_sha256="a" * 64,
            )

            assert result_a.status is ReplayStatus.ACCEPT_NEW

            session_b.execute(
                text("SET LOCAL lock_timeout = '500ms'")
            )

            # The first transaction must prevent a second transaction
            # from modifying the same device's replay state.
            with pytest.raises(DBAPIError) as error:
                PostgresReplayGuard(session_b).evaluate(
                    device_id="DEV-1",
                    boot_id="BOOT-1",
                    sequence_no=2,
                    packet_id="P2",
                    payload_sha256="b" * 64,
                )

            original = error.value.orig

            sqlstate = (
                getattr(original, "sqlstate", None)
                or getattr(original, "pgcode", None)
            )

            assert sqlstate == "55P03"

            session_b.rollback()
            session_a.commit()

            # After the first transaction commits, the next packet
            # can continue normally.
            result_b = PostgresReplayGuard(session_b).evaluate(
                device_id="DEV-1",
                boot_id="BOOT-1",
                sequence_no=2,
                packet_id="P2",
                payload_sha256="b" * 64,
            )

            assert result_b.status is ReplayStatus.ACCEPT_NEW

            session_b.commit()


def test_concurrent_replay_isolates_different_devices(
    concurrent_connections,
):
    first, second = concurrent_connections

    with Session(bind=first) as session_a:
        with Session(bind=second) as session_b:
            result_a = PostgresReplayGuard(session_a).evaluate(
                device_id="DEV-1",
                boot_id="BOOT-1",
                sequence_no=1,
                packet_id="P1",
                payload_sha256="a" * 64,
            )

            session_b.execute(
                text("SET LOCAL lock_timeout = '2s'")
            )

            result_b = PostgresReplayGuard(session_b).evaluate(
                device_id="DEV-2",
                boot_id="BOOT-1",
                sequence_no=1,
                packet_id="P1",
                payload_sha256="b" * 64,
            )

            assert result_a.status is ReplayStatus.ACCEPT_NEW
            assert result_b.status is ReplayStatus.ACCEPT_NEW

            session_b.commit()
            session_a.commit()


def test_processor_malformed_envelope_evidence(world):
    processor, _ = make_processor(world)

    stage(world, b"not-a-valid-packet")

    result = worker(world, processor).process_next(
        now=world[3],
    )

    assert result.status is InboxStatus.FAILED
    assert result.error_code == "MALFORMED_ENVELOPE"

    stored = counts(world)

    assert stored["c4_accepted_telemetry"] == 0
    assert stored["c4_behavioral_state"] == 0
    assert stored["c4_replay_packets"] == 0
    assert stored["component_evidence_events"] == 1

    with Session(bind=world[0]) as session:
        row = session.execute(text("""
            SELECT packet_id, device_id, payload
            FROM pg_temp.component_evidence_events
        """)).mappings().one()

        assert row["packet_id"].startswith("unparsed:")
        assert row["device_id"] is None
        assert row["payload"]["packet_id_is_synthetic"] is True
        assert row["payload"]["packet_identity_verified"] is False
        assert row["payload"]["expected_device_id"] == "DEV-1"
        assert row["payload"]["routing_outcome"] == "REJECT"


def test_processor_malformed_audit_failure_retries(world):
    connection, _, _, now = world
    processor, _ = make_processor(world)

    stage(world, b"not-a-valid-packet")

    with connection.begin():
        connection.execute(text("""
            ALTER TABLE pg_temp.component_evidence_events
            ADD CONSTRAINT c4_test_block_audit CHECK (FALSE)
        """))

    runner = worker(world, processor)

    failed = runner.process_next(now=now)

    assert failed.status is InboxStatus.PENDING
    assert failed.error_code == "PROCESSING_RETRY"
    assert counts(world)["component_evidence_events"] == 0

    with connection.begin():
        connection.execute(text("""
            ALTER TABLE pg_temp.component_evidence_events
            DROP CONSTRAINT c4_test_block_audit
        """))

    retried = runner.process_next(
        now=now + timedelta(seconds=1),
    )

    assert retried.status is InboxStatus.FAILED
    assert retried.error_code == "MALFORMED_ENVELOPE"
    assert counts(world)["component_evidence_events"] == 1
    assert counts(world)["c4_accepted_telemetry"] == 0


def test_processor_adapter_rejection_identity_is_unverified(world):
    processor, model = make_processor(world)

    packet = json.loads(make_raw(world))
    packet["signed_fields"]["zone_id"] = "Z99"

    stage(world, json.dumps(packet).encode())

    result = worker(world, processor).process_next(
        now=world[3],
    )

    assert result.status is InboxStatus.REJECTED
    assert result.error_code == "TELEMETRY_ADAPTER_ERROR"
    assert model.calls == 0

    with Session(bind=world[0]) as session:
        row = session.execute(text("""
            SELECT packet_id, device_id, payload
            FROM pg_temp.component_evidence_events
        """)).mappings().one()

        assert row["device_id"] is None
        assert row["payload"]["packet_identity_verified"] is False
        assert row["payload"]["packet_id_is_synthetic"] is False
        assert row["payload"]["expected_device_id"] == "DEV-1"
        assert row["payload"]["routing_outcome"] == "REJECT"

    assert counts(world)["c4_accepted_telemetry"] == 0


@pytest.fixture
def monitoring_world(world):
    connection = world[0]

    with connection.begin():
        connection.execute(text("""
            CREATE TEMP TABLE c4_c1_delivery_receipts (
                observation_id TEXT PRIMARY KEY
                    REFERENCES c4_accepted_telemetry(observation_id),
                c4_assessment_id TEXT NOT NULL,
                processing_reference TEXT NOT NULL,
                acknowledged_at TIMESTAMPTZ NOT NULL DEFAULT now()
            ) ON COMMIT PRESERVE ROWS
        """))

    return world


def monitoring_summary(
    world,
    *,
    origin=SourceOrigin.SIMULATED,
    zone=None,
    start=None,
    end=None,
):
    connection, _, _, now = world

    with Session(bind=connection) as session:
        return PostgresC4Monitoring(session).summary(
            source_origin=origin,
            zone_id=zone,
            window_start=start or now - timedelta(hours=1),
            window_end=end or now + timedelta(hours=1),
        )


def test_monitoring_security_counts(monitoring_world):
    world = monitoring_world
    processor, _ = make_processor(world)

    raw = make_raw(world)

    stage(world, raw, "ACCEPT-1")
    worker(world, processor).process_next(now=world[3])

    stage(world, raw, "DUPLICATE-1")
    worker(world, processor).process_next(now=world[3])

    modified = json.loads(raw)
    modified["signed_fields"]["sequence_no"] += 10

    stage(world, json.dumps(modified).encode(), "REJECT-1")
    worker(world, processor).process_next(now=world[3])

    suspicious, _ = make_processor(world, probability=0.9)

    second_packet = json.dumps(
        world[2].sign_telemetry(
            packet_id="PKT-2",
            sequence_no=2,
            observed_at=world[3] - timedelta(seconds=1),
        ).envelope
    ).encode()

    stage(world, second_packet, "QUARANTINE-1")
    worker(world, suspicious).process_next(now=world[3])

    stage(world, b"malformed-packet", "MALFORMED-1")
    worker(world, processor).process_next(now=world[3])

    report = monitoring_summary(world)

    security = report["security"]

    assert security["total_events"] == 5
    assert security["accepted_events"] == 2
    assert security["quarantined_events"] == 1
    assert security["rejected_events"] == 2
    assert security["duplicate_events"] == 1
    assert security["acceptance_percentage"] == 40.0

    assert report["rejection_reasons"]["SIGNATURE_INVALID"] == 1
    assert report["rejection_reasons"]["MALFORMED_ENVELOPE"] == 1

    assert report["handover"]["accepted_observations"] == 1
    assert report["handover"]["c1_pending"] == 1
    assert report["inbox"]["malformed_failed"] == 1
    assert report["inbox"]["operational_failed"] == 0

    assert report["registry"]["registered_devices"] == 1
    assert report["registry"]["active_certificates"] == 1


def test_monitoring_respects_filters(monitoring_world):
    world = monitoring_world

    processor, _ = make_processor(world)

    stage(world, make_raw(world))

    worker(world, processor).process_next(now=world[3])

    other_origin = next(
        origin
        for origin in SourceOrigin
        if origin is not SourceOrigin.SIMULATED
    )

    assert monitoring_summary(
        world,
        origin=other_origin,
    )["security"]["total_events"] == 0

    assert monitoring_summary(
        world,
        zone="OTHER-ZONE",
    )["security"]["total_events"] == 0

    empty = monitoring_summary(
        world,
        start=world[3] + timedelta(hours=2),
        end=world[3] + timedelta(hours=3),
    )

    assert empty["security"]["total_events"] == 0
    assert empty["security"]["acceptance_percentage"] is None


def test_monitoring_tracks_operational_failures(monitoring_world):
    world = monitoring_world
    connection, _, _, now = world

    processor, _ = make_processor(world)

    stage(world, make_raw(world))

    with connection.begin():
        connection.execute(text("""
            ALTER TABLE pg_temp.component_evidence_events
            ADD CONSTRAINT monitoring_block_write CHECK (FALSE)
        """))

    runner = worker(world, processor)

    first = runner.process_next(now=now)

    assert first.status is InboxStatus.PENDING

    pending = monitoring_summary(world)

    assert pending["inbox"]["retry_pending"] == 1
    assert pending["security"]["total_events"] == 0

    runner.process_next(now=now + timedelta(seconds=1))

    failed = runner.process_next(
        now=now + timedelta(seconds=2),
    )

    assert failed.status is InboxStatus.FAILED

    report = monitoring_summary(world)

    assert report["inbox"]["operational_failed"] == 1
    assert report["inbox"]["retry_exhausted"] == 1
    assert report["inbox"]["additional_attempts"] == 2
    assert report["security"]["rejected_events"] == 0


def test_monitoring_tracks_c1_delivery(monitoring_world):
    world = monitoring_world

    processor, _ = make_processor(world)

    stage(world, make_raw(world))

    worker(world, processor).process_next(now=world[3])

    before = monitoring_summary(world)

    assert before["handover"]["c1_pending"] == 1

    consumer = PostgresC1HandoffWorker(
        lambda: Session(bind=world[0]),
        lambda session, item: "TEST-C1-REFERENCE",
        source_origin=SourceOrigin.SIMULATED,
    )

    assert consumer.process_next() is not None

    after = monitoring_summary(world)

    assert after["handover"]["c1_acknowledged"] == 1
    assert after["handover"]["c1_pending"] == 0


def test_monitoring_rejects_invalid_window(monitoring_world):
    world = monitoring_world

    with pytest.raises(ValueError, match="Invalid monitoring time"):
        monitoring_summary(
            world,
            start=world[3],
            end=world[3],
        )


INGEST_URL = "/api/v1/telemetry/ingest"

INGEST_HEADERS = {
    "Authorization": "Bearer test-device-1",
    "Content-Type": "application/json",
}


@pytest.fixture
def ingest_api_client(concurrent_connections):
    connection, _ = concurrent_connections

    schema = connection.execute(
        text("SELECT current_schema()")
    ).scalar_one()

    connection.rollback()

    assert schema.startswith("c4_test_")

    calls = {"sessions": 0}

    @contextmanager
    def session_factory():
        calls["sessions"] += 1

        with connection.engine.connect() as api_connection:
            api_connection.exec_driver_sql(
                f'SET search_path TO "{schema}", pg_catalog'
            )

            assert api_connection.execute(
                text("SELECT current_schema()")
            ).scalar_one() == schema

            api_connection.commit()

            with Session(bind=api_connection) as session:
                yield session

    def authorize(authorization: str | None = Header(default=None)):
        if authorization == "Bearer test-device-1":
            return IngestBinding(
                "DEV-1",
                "Z01",
                SourceOrigin.SIMULATED,
            )

        if authorization == "Bearer test-device-2":
            return IngestBinding(
                "DEV-2",
                "Z02",
                SourceOrigin.SIMULATED,
            )

        if authorization == "Bearer other-origin":
            return IngestBinding(
                "DEV-1",
                "Z01",
                SourceOrigin.PHYSICAL_DEMO,
            )

        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    app = FastAPI()

    app.include_router(
        build_c4_ingest_router(
            session_factory=session_factory,
            authorize=authorize,
        )
    )

    from components.c4_trust.monitoring_api import (
        MonitoringAccess,
        build_c4_monitoring_router,
    )

    def authorize_monitoring(
        authorization: str | None = Header(default=None),
    ):
        if authorization != "Bearer test-monitor":
            raise HTTPException(status_code=401, detail="Access denied")

        return MonitoringAccess(
            allowed_origins=frozenset({SourceOrigin.SIMULATED}),
            allowed_zones=frozenset({"Z01"}),
        )

    app.include_router(
        build_c4_monitoring_router(
            session_factory=session_factory,
            authorize=authorize_monitoring,
        )
    )

    with TestClient(app) as client:
        yield client, connection, calls


def test_ingest_api_preserves_original_bytes(ingest_api_client):
    client, connection, _ = ingest_api_client

    raw = b'{ "signed_fields": { "device_id": "UNTRUSTED-CLAIM" } }'

    response = client.post(
        INGEST_URL,
        content=raw,
        headers=INGEST_HEADERS,
    )

    assert response.status_code == 202

    receipt = response.json()
    assert receipt["status"] == "PENDING"

    with Session(bind=connection) as session:
        record = PostgresInboxStore(session).get(
            receipt["staging_id"],
        )

        assert record.raw_envelope == raw
        assert record.expected_device_id == "DEV-1"
        assert record.expected_zone == "Z01"
        assert record.source_origin is SourceOrigin.SIMULATED
        assert record.received_at.utcoffset() is not None

    status = client.get(
        response.headers["location"],
        headers=INGEST_HEADERS,
    )

    assert status.status_code == 200
    assert status.json()["status"] == "PENDING"
    assert "raw_envelope" not in status.json()
    assert "error_detail" not in status.json()


def test_ingest_api_requires_authentication(ingest_api_client):
    client, _, calls = ingest_api_client

    response = client.post(
        INGEST_URL,
        content=b"{}",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 401
    assert calls["sessions"] == 0


@pytest.mark.parametrize(
    ("headers", "body", "expected_status"),
    [
        (
            {"Content-Type": "text/plain"},
            b"{}",
            415,
        ),
        (
            {"Content-Encoding": "gzip"},
            b"{}",
            415,
        ),
        (
            {},
            b"x" * (MAX_ENVELOPE_BYTES + 1),
            413,
        ),
    ],
)
def test_ingest_api_rejects_invalid_transport(
    ingest_api_client,
    headers,
    body,
    expected_status,
):
    client, _, calls = ingest_api_client

    response = client.post(
        INGEST_URL,
        content=body,
        headers={**INGEST_HEADERS, **headers},
    )

    assert response.status_code == expected_status
    assert calls["sessions"] == 0


def test_ingest_api_limits_streamed_body(ingest_api_client):
    client, _, calls = ingest_api_client

    response = client.post(
        INGEST_URL,
        content=iter([
            b"a" * MAX_ENVELOPE_BYTES,
            b"b",
        ]),
        headers=INGEST_HEADERS,
    )

    assert response.status_code == 413
    assert calls["sessions"] == 0


def test_ingest_api_stages_malformed_envelope(ingest_api_client):
    client, connection, _ = ingest_api_client

    response = client.post(
        INGEST_URL,
        content=b"not-json",
        headers=INGEST_HEADERS,
    )

    assert response.status_code == 202

    with Session(bind=connection) as session:
        record = PostgresInboxStore(session).get(
            response.json()["staging_id"],
        )

        assert record.raw_envelope == b"not-json"
        assert record.status is InboxStatus.PENDING


def test_ingest_api_status_is_scoped_to_binding(ingest_api_client):
    client, _, _ = ingest_api_client

    submitted = client.post(
        INGEST_URL,
        content=b"{}",
        headers=INGEST_HEADERS,
    )

    assert submitted.status_code == 202

    for token in (
        "Bearer test-device-2",
        "Bearer other-origin",
    ):
        response = client.get(
            submitted.headers["location"],
            headers={"Authorization": token},
        )

        assert response.status_code == 404


def test_ingest_api_invalid_status_identifier(ingest_api_client):
    client, _, calls = ingest_api_client

    response = client.get(
        INGEST_URL + "/invalid-staging-id",
        headers=INGEST_HEADERS,
    )

    assert response.status_code == 404
    assert calls["sessions"] == 0


def test_ingest_api_database_failure_is_sanitized(ingest_api_client):
    client, connection, _ = ingest_api_client

    with connection.begin():
        connection.execute(text("""
            ALTER TABLE c4_ingest_inbox
            ADD CONSTRAINT c4_test_block_ingest CHECK (FALSE)
        """))

    response = client.post(
        INGEST_URL,
        content=b"{}",
        headers=INGEST_HEADERS,
    )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Telemetry staging unavailable"
    )

    with Session(bind=connection) as session:
        count = session.execute(
            text("SELECT count(*) FROM c4_ingest_inbox")
        ).scalar_one()

        assert count == 0

# ---------------------------------------------------------
# Full HTTP -> C4 -> PostgreSQL -> C1 integration
# ---------------------------------------------------------

@pytest.fixture
def full_http_world(ingest_api_client, world):
    client, connection, _ = ingest_api_client
    source, ca, sim, _ = world

    with Session(bind=source) as session:
        certificate = dict(
            session.execute(text("""
                SELECT certificate_id, device_id, serial_number,
                       fingerprint_sha256, subject_device_id,
                       status, not_before, not_after,
                       public_key_sha256, certificate_pem
                FROM pg_temp.c4_device_certificates
                WHERE device_id = 'DEV-1'
            """)).mappings().one()
        )

    with connection.begin():
        schema = connection.execute(
            text("SELECT current_schema()")
        ).scalar_one()

        assert re.fullmatch(r"c4_test_[0-9a-f]{32}", schema)

        existing = {
            "c4_devices",
            "c4_ingest_inbox",
            "c4_replay_packets",
            "c4_replay_sessions",
        }

        for ddl in TEMP_SCHEMAS:
            match = re.match(
                r"\s*CREATE TEMP TABLE\s+(\w+)",
                ddl,
                flags=re.IGNORECASE,
            )
            assert match is not None

            name = match.group(1)

            if name in existing:
                continue

            statement = re.sub(
                r"CREATE TEMP TABLE",
                "CREATE TABLE",
                ddl,
                count=1,
                flags=re.IGNORECASE,
            )
            statement = re.sub(
                r"ON COMMIT PRESERVE ROWS",
                "",
                statement,
                flags=re.IGNORECASE,
            )
            connection.execute(text(statement))

        evidence = ComponentEvidenceRecord.__table__
        assert evidence.schema is None

        connection.exec_driver_sql(
            str(CreateTable(evidence).compile(
                dialect=connection.dialect
            ))
        )

        connection.execute(text("""
            INSERT INTO c4_device_certificates (
                certificate_id, device_id, serial_number,
                fingerprint_sha256, subject_device_id,
                status, not_before, not_after,
                public_key_sha256, certificate_pem
            )
            VALUES (
                :certificate_id, :device_id, :serial_number,
                :fingerprint_sha256, :subject_device_id,
                :status, :not_before, :not_after,
                :public_key_sha256, :certificate_pem
            )
        """), certificate)

        connection.execute(text("""
            CREATE TABLE c4_c1_delivery_receipts (
                observation_id TEXT PRIMARY KEY
                    REFERENCES c4_accepted_telemetry(observation_id),
                c4_assessment_id TEXT NOT NULL,
                processing_reference TEXT NOT NULL,
                acknowledged_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """))

        connection.execute(text("""
            CREATE TABLE c1_test_results (
                observation_id TEXT PRIMARY KEY,
                packet_id TEXT NOT NULL,
                correlation_id TEXT NOT NULL
            )
        """))

        for table in (
            *EFFECT_TABLES,
            "c4_devices",
            "c4_device_certificates",
            "c4_ingest_inbox",
            "c4_c1_delivery_receipts",
            "c1_test_results",
        ):
            assert connection.execute(
                text("""
                    SELECT to_regclass(:name) =
                           to_regclass(:qualified)
                """),
                {
                    "name": table,
                    "qualified": f"{schema}.{table}",
                },
            ).scalar_one() is True

    return client, (connection, ca, sim, datetime.now(UTC))


def pipeline_raw(pipeline):
    _, _, sim, _ = pipeline

    return json.dumps(
        sim.sign_telemetry(
            packet_id="HTTP-PACKET-1",
            sequence_no=1,
            observed_at=datetime.now(UTC) - timedelta(seconds=1),
            measurements=[
                {
                    "sensor_instance_id": "rain-1",
                    "sensor_type": "RAINGAUGE",
                    "value": 12.5,
                    "unit": "mm",
                }
            ],
            device_health={"battery_voltage": 3.7},
        ).envelope
    ).encode()


def pipeline_submit(client, raw):
    response = client.post(
        INGEST_URL,
        content=raw,
        headers=INGEST_HEADERS,
    )

    assert response.status_code == 202, response.text
    receipt = response.json()
    assert receipt["status"] == "PENDING"

    staging_id = receipt["staging_id"]

    pending = client.get(
        f"{INGEST_URL}/{staging_id}",
        headers=INGEST_HEADERS,
    )

    assert pending.status_code == 200
    assert pending.json()["status"] == "PENDING"

    return staging_id


def pipeline_status(client, staging_id, expected):
    response = client.get(
        f"{INGEST_URL}/{staging_id}",
        headers=INGEST_HEADERS,
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == expected.value
    return data


def pipeline_monitor(client):
    response = client.get(
        "/api/v1/c4/monitoring/summary",
        params={
            "source": SourceOrigin.SIMULATED.value,
            "window_hours": 24,
            "zone": "Z01",
        },
        headers={"Authorization": "Bearer test-monitor"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "AVAILABLE"
    return response.json()


def pipeline_c1_worker(pipeline, staging_id, assessment_id, fail=False):
    from components.c4_trust.c1_handoff import PostgresC1HandoffWorker

    connection = pipeline[0]

    def handler(session, item):
        packet = item.packet

        assert packet.packet_id == "HTTP-PACKET-1"
        assert packet.device_id == "DEV-1"
        assert packet.zone_id == "Z01"
        assert packet.source_origin is SourceOrigin.SIMULATED
        assert packet.correlation_id == staging_id
        assert item.c4_assessment_id == assessment_id

        assert len(packet.measurements) == 1
        measurement = packet.measurements[0]

        assert measurement.sensor_instance_id == "rain-1"
        assert measurement.value == pytest.approx(12.5)
        assert measurement.unit == "mm"
        assert packet.device_health.battery_voltage == pytest.approx(3.7)

        session.execute(
            text("""
                INSERT INTO c1_test_results (
                    observation_id, packet_id, correlation_id
                )
                VALUES (:observation_id, :packet_id, :correlation_id)
            """),
            {
                "observation_id": item.observation_id,
                "packet_id": packet.packet_id,
                "correlation_id": packet.correlation_id,
            },
        )

        if fail:
            raise RuntimeError("Controlled C1 processing failure")

        return f"C1-TEST-{item.observation_id}"

    return PostgresC1HandoffWorker(
        lambda: Session(bind=connection),
        handler,
        source_origin=SourceOrigin.SIMULATED,
    )


def test_http_pipeline_accept_and_duplicate(full_http_world):
    client, pipeline = full_http_world

    raw = pipeline_raw(pipeline)
    staging_id = pipeline_submit(client, raw)
    processor, model = make_processor(pipeline)

    result = worker(pipeline, processor).process_next(
        now=datetime.now(UTC)
    )

    assert result.status is InboxStatus.ACCEPTED
    assert result.assessment.routing_outcome is C4RoutingOutcome.ACCEPT
    assert model.calls == 1

    status = pipeline_status(client, staging_id, InboxStatus.ACCEPTED)
    assert status["assessment_id"] == result.assessment.assessment_id
    assert status["routing_outcome"] == "ACCEPT"

    c1 = pipeline_c1_worker(
        pipeline,
        staging_id,
        result.assessment.assessment_id,
    )

    receipt = c1.process_next()

    assert receipt is not None
    assert receipt.packet_id == "HTTP-PACKET-1"
    assert receipt.c4_assessment_id == result.assessment.assessment_id
    assert c1.process_next() is None

    # Retry the exact signed payload after recreating the C4 processor.
    duplicate_id = pipeline_submit(client, raw)

    restarted, second_model = make_processor(
        pipeline,
        probability=0.99,
        threshold=0.05,
    )

    duplicate = worker(pipeline, restarted).process_next(
        now=datetime.now(UTC)
    )

    assert duplicate.status is InboxStatus.ACCEPTED
    assert "DUPLICATE_RETRANSMISSION" in duplicate.assessment.reason_codes
    assert second_model.calls == 0

    pipeline_status(client, duplicate_id, InboxStatus.ACCEPTED)
    assert c1.process_next() is None

    summary = pipeline_monitor(client)

    assert summary["security"]["accepted_events"] == 2
    assert summary["security"]["duplicate_events"] == 1
    assert summary["handover"]["accepted_observations"] == 1
    assert summary["handover"]["c1_acknowledged"] == 1
    assert summary["handover"]["c1_pending"] == 0


@pytest.mark.parametrize(
    ("scenario", "probability", "expected"),
    [
        ("invalid_signature", 0.1, InboxStatus.REJECTED),
        ("suspicious_behavior", 0.9, InboxStatus.QUARANTINED),
        ("model_unavailable", None, InboxStatus.QUARANTINED),
    ],
)
def test_http_pipeline_blocks_untrusted_data(
    full_http_world, scenario, probability, expected
):
    client, pipeline = full_http_world
    raw = pipeline_raw(pipeline)

    if scenario == "invalid_signature":
        packet = json.loads(raw)
        packet["signed_fields"]["sequence_no"] += 1
        raw = json.dumps(packet).encode()

    staging_id = pipeline_submit(client, raw)
    processor, model = make_processor(pipeline, probability=probability)

    result = worker(pipeline, processor).process_next(
        now=datetime.now(UTC)
    )

    assert result.status is expected
    pipeline_status(client, staging_id, expected)

    if scenario == "invalid_signature":
        assert "SIGNATURE_INVALID" in result.assessment.reason_codes
        assert model.calls == 0

    if scenario == "model_unavailable":
        assert "MODEL_UNAVAILABLE" in result.assessment.reason_codes

    c1 = pipeline_c1_worker(
        pipeline,
        staging_id,
        result.assessment.assessment_id,
    )

    assert c1.process_next() is None

    summary = pipeline_monitor(client)

    assert summary["security"]["total_events"] == 1
    assert summary["handover"]["accepted_observations"] == 0
    assert summary["handover"]["c1_acknowledged"] == 0

    if expected is InboxStatus.REJECTED:
        assert summary["security"]["rejected_events"] == 1
    else:
        assert summary["security"]["quarantined_events"] == 1


def test_http_pipeline_c1_failure_and_retry(full_http_world):
    client, pipeline = full_http_world

    staging_id = pipeline_submit(client, pipeline_raw(pipeline))
    processor, _ = make_processor(pipeline)

    result = worker(pipeline, processor).process_next(
        now=datetime.now(UTC)
    )

    assert result.status is InboxStatus.ACCEPTED

    failing = pipeline_c1_worker(
        pipeline,
        staging_id,
        result.assessment.assessment_id,
        fail=True,
    )

    with pytest.raises(RuntimeError, match="Controlled C1"):
        failing.process_next()

    # The callback's database write and receipt must both roll back.
    with Session(bind=pipeline[0]) as session:
        assert session.execute(
            text("SELECT count(*) FROM c1_test_results")
        ).scalar_one() == 0

        assert session.execute(
            text("SELECT count(*) FROM c4_c1_delivery_receipts")
        ).scalar_one() == 0

    pending = pipeline_monitor(client)

    assert pending["handover"]["accepted_observations"] == 1
    assert pending["handover"]["c1_pending"] == 1

    recovered = pipeline_c1_worker(
        pipeline,
        staging_id,
        result.assessment.assessment_id,
    )

    assert recovered.process_next() is not None
    assert recovered.process_next() is None

    completed = pipeline_monitor(client)

    assert completed["handover"]["c1_acknowledged"] == 1
    assert completed["handover"]["c1_pending"] == 0



@pytest.fixture
def research_model_settings():
    import os
    from pathlib import Path

    directory = os.environ.get("GEONEX_C4_RESEARCH_MODEL_DIR")
    digest = os.environ.get("GEONEX_C4_RESEARCH_BUNDLE_SHA256")

    if not directory and not digest:
        pytest.skip("Frozen research model not configured")

    assert directory and digest

    return Path(directory), digest


def make_research_worker(world, settings):
    from components.c4_trust.research_worker import build_research_worker

    connection, ca, _, _ = world
    directory, digest = settings

    return build_research_worker(
        lambda: Session(bind=connection),
        ca.certificate,
        context_resolver=lambda session, record: PacketProcessingContext(
            operating_mode="IDLE",
            expected_interval_seconds=300,
        ),
        model_directory=directory,
        expected_bundle_sha256=digest,
        worker_id="integration-research-worker",
    )


def test_frozen_research_worker_inference(
    world, research_model_settings
):
    from components.c4_trust.runtime_model import load_research_runtime_model

    directory, digest = research_model_settings

    runtime = load_research_runtime_model(
        directory,
        expected_bundle_sha256=digest,
    )

    raw_packet = make_raw(world)
    stage(world, raw_packet)

    runner = make_research_worker(world, research_model_settings)
    result = runner.process_next(now=world[3])

    assert result.assessment is not None

    assessment = result.assessment

    assert assessment.mandatory_security_pass
    assert assessment.model_version == runtime.model_version
    assert assessment.behavioural_score is not None

    score = assessment.behavioural_score

    assert 0.0 <= score <= 1.0

    expected = (
        InboxStatus.QUARANTINED
        if score >= runtime.threshold
        else InboxStatus.ACCEPTED
    )

    assert result.status is expected

    stored = counts(world)

    assert stored["c4_behavioral_decisions"] == 1
    assert stored["c4_accepted_telemetry"] == int(
        expected is InboxStatus.ACCEPTED
    )


def test_frozen_research_worker_rejects_invalid_signature(
    world, research_model_settings
):
    packet = json.loads(make_raw(world))
    packet["signed_fields"]["sequence_no"] += 1

    stage(world, json.dumps(packet).encode())

    runner = make_research_worker(world, research_model_settings)
    result = runner.process_next(now=world[3])

    assert result.status is InboxStatus.REJECTED
    assert not result.assessment.mandatory_security_pass
    assert "SIGNATURE_INVALID" in result.assessment.reason_codes

    stored = counts(world)

    assert stored["c4_behavioral_decisions"] == 0
    assert stored["c4_accepted_telemetry"] == 0
    assert stored["c4_behavioral_state"] == 0


def test_frozen_research_worker_excludes_physical_telemetry(
    world, research_model_settings
):
    connection, _, _, now = world

    physical = InboxRecord(
        staging_id="PHYSICAL-1",
        raw_envelope=make_raw(world),
        received_at=now,
        expected_device_id="DEV-PHYSICAL",
        expected_zone="Z01",
        source_origin=SourceOrigin.PHYSICAL_DEMO,
    )

    with Session(bind=connection) as session:
        assert PostgresInboxStore(session).enqueue(physical)
        session.commit()

    runner = make_research_worker(world, research_model_settings)

    assert runner.process_next(now=now) is None

    with Session(bind=connection) as session:
        stored = PostgresInboxStore(session).get("PHYSICAL-1")

        assert stored.status is InboxStatus.PENDING
        assert stored.attempts == 0

    assert all(value == 0 for value in counts(world).values())



def test_frozen_research_full_pipeline(
    full_http_world, research_model_settings
):
    from components.c4_trust.behavioral_features import (
        MODE_INTERVALS_SECONDS,
    )
    from components.c4_trust.c1_handoff import PostgresC1HandoffWorker
    from components.c4_trust.research_worker import build_research_worker
    from components.c4_trust.runtime_model import load_research_runtime_model

    client, pipeline = full_http_world
    connection, ca, sim, _ = pipeline
    directory, digest = research_model_settings

    runtime = load_research_runtime_model(
        directory,
        expected_bundle_sha256=digest,
    )

    mode = "EMERGENCY"
    interval = MODE_INTERVALS_SECONDS[mode]

    def new_worker():
        return build_research_worker(
            lambda: Session(bind=connection),
            ca.certificate,
            context_resolver=lambda session, record: (
                PacketProcessingContext(
                    operating_mode=mode,
                    expected_interval_seconds=interval,
                )
            ),
            model_directory=directory,
            expected_bundle_sha256=digest,
            worker_id="full-research-worker",
        )

    runner = new_worker()

    observed = datetime.now(UTC) - timedelta(
        seconds=interval * 8 + 5
    )

    accepted = {}
    quarantined = []
    results = []

    for index in range(10):
        factor = 1.0 if index < 5 else 0.2
        observed += timedelta(seconds=interval * factor)

        packet_id = f"RESEARCH-PACKET-{index}"

        envelope = sim.sign_telemetry(
            packet_id=packet_id,
            observed_at=observed,
            measurements=[
                {
                    "sensor_instance_id": "rain-1",
                    "sensor_type": "RAINGAUGE",
                    "value": 1.5,
                    "unit": "mm",
                }
            ],
            device_health={
                "battery_voltage": 4.1,
                "restart_count": 0,
                "sensor_read_error": False,
            },
        ).envelope

        envelope["gateway"] = {
            "received_at": datetime.now(UTC).isoformat(),
            "rssi_dbm": -70,
            "snr_db": 9,
            "retry_count": 0,
            "gateway_id": "SIM-GATEWAY",
        }

        raw_packet = json.dumps(envelope).encode()
        staging_id = pipeline_submit(client, raw_packet)

        result = runner.process_next(now=datetime.now(UTC))
        assessment = result.assessment

        assert assessment is not None
        assert assessment.mandatory_security_pass
        assert assessment.model_version == runtime.model_version

        score = assessment.behavioural_score
        assert score is not None

        expected = (
            InboxStatus.QUARANTINED
            if score >= runtime.threshold
            else InboxStatus.ACCEPTED
        )

        assert result.status is expected

        pipeline_status(client, staging_id, expected)

        if expected is InboxStatus.ACCEPTED:
            accepted[packet_id] = (
                staging_id,
                assessment.assessment_id,
            )
        else:
            quarantined.append(packet_id)

        results.append({
            "packet_id": packet_id,
            "scenario": "NORMAL" if index < 5 else "BURST",
            "score": score,
            "status": expected.value,
        })

        last_raw = raw_packet
        last_result = result

    print(json.dumps(results, indent=2))

    assert accepted, "No accepted packets in this scenario"
    assert quarantined, "No quarantined packets in this scenario"

    # Restart the worker and retry the final identical packet.
    duplicate_id = pipeline_submit(client, last_raw)

    duplicate = new_worker().process_next(
        now=datetime.now(UTC)
    )

    assert duplicate.status is last_result.status
    assert "DUPLICATE_RETRANSMISSION" in duplicate.assessment.reason_codes
    assert duplicate.assessment.model_version == runtime.model_version
    assert duplicate.assessment.behavioural_score == pytest.approx(
        last_result.assessment.behavioural_score
    )

    pipeline_status(client, duplicate_id, duplicate.status)

    # Modify signed content; C4 must reject it.
    modified = json.loads(last_raw)
    modified["signed_fields"]["sequence_no"] += 1

    invalid_id = pipeline_submit(
        client, json.dumps(modified).encode()
    )

    rejected = runner.process_next(now=datetime.now(UTC))

    assert rejected.status is InboxStatus.REJECTED
    assert "SIGNATURE_INVALID" in rejected.assessment.reason_codes

    pipeline_status(client, invalid_id, InboxStatus.REJECTED)

    # Validate C1 handoff using a transaction-bound test callback.
    delivered = set()

    def c1_handler(session, item):
        packet = item.packet

        assert packet.packet_id in accepted
        assert packet.source_origin is SourceOrigin.SIMULATED
        assert packet.packet_id not in delivered

        staging_id, assessment_id = accepted[packet.packet_id]

        assert packet.correlation_id == staging_id
        assert item.c4_assessment_id == assessment_id

        session.execute(
            text("""
                INSERT INTO c1_test_results (
                    observation_id, packet_id, correlation_id
                )
                VALUES (
                    :observation_id, :packet_id, :correlation_id
                )
            """),
            {
                "observation_id": item.observation_id,
                "packet_id": packet.packet_id,
                "correlation_id": packet.correlation_id,
            },
        )

        delivered.add(packet.packet_id)

        return f"C1-TEST-{item.observation_id}"

    c1 = PostgresC1HandoffWorker(
        lambda: Session(bind=connection),
        c1_handler,
        source_origin=SourceOrigin.SIMULATED,
    )

    while c1.process_next() is not None:
        pass

    assert delivered == set(accepted)
    assert not delivered.intersection(quarantined)

    # Validate monitoring and handoff counts.
    summary = pipeline_monitor(client)

    assert summary["security"]["total_events"] == 12
    assert summary["security"]["duplicate_events"] == 1
    assert summary["security"]["rejected_events"] == 1

    assert summary["handover"]["accepted_observations"] == len(accepted)
    assert summary["handover"]["c1_acknowledged"] == len(accepted)
    assert summary["handover"]["c1_pending"] == 0

    print(json.dumps({
        "unique_valid_packets": 10,
        "accepted": len(accepted),
        "quarantined": len(quarantined),
        "duplicate_retransmissions": 1,
        "rejected": 1,
        "delivered_to_c1_test_callback": len(delivered),
        "model_version": runtime.model_version,
        "threshold": runtime.threshold,
        "production_approved": False,
    }, indent=2))


def test_frozen_research_dynamic_mode_context(
    world,
    research_model_settings,
    monkeypatch,
):
    from components.c4_trust.behavioral_features import (
        MODE_INTERVALS_SECONDS,
    )
    from components.c4_trust.postgres_behavioral import (
        PostgresBehavioralFeatureExtractor,
    )
    from components.c4_trust.research_mode_context import (
        ResearchModeTimeline,
        applied_mode_from_ack,
    )
    from components.c4_trust.research_worker import (
        build_research_worker,
    )
    from shared.contracts.commands import (
        CommandAcknowledgement,
        DeviceCommand,
    )
    from shared.enums import (
        CommandStatus,
        CommandType,
        OperatingMode,
    )

    connection, ca, simulator, now = world

    directory, digest = research_model_settings

    base = (
        now - timedelta(seconds=150)
    ).replace(microsecond=0)

    schedule = [
        (0, OperatingMode.IDLE),
        (60, OperatingMode.RISK),
        (75, OperatingMode.WARNING),
        (80, OperatingMode.EMERGENCY),
    ]

    policy = {
        ("research-v1", mode): interval
        for mode, interval in MODE_INTERVALS_SECONDS.items()
    }

    records = []
    plan = {}

    for index, (offset, mode) in enumerate(schedule):
        observed = base + timedelta(seconds=offset)
        applied = observed - timedelta(seconds=2)

        command = DeviceCommand(
            schema_version="1.0",
            command_id=f"MODE-CMD-{index}",
            target_device_id="DEV-1",
            zone_id="Z01",
            command_type=CommandType.APPLY_MODE,
            requested_mode=mode,
            policy_version="research-v1",
            issued_at=observed - timedelta(seconds=10),
            expires_at=observed + timedelta(seconds=10),
        )

        acknowledgement = CommandAcknowledgement(
            schema_version="1.0",
            command_id=command.command_id,
            device_id="DEV-1",
            received_at=observed - timedelta(seconds=5),
            applied_at=applied,
            status=CommandStatus.APPLIED,
            active_mode=mode,
            active_policy_version="research-v1",
        )

        records.append(
            applied_mode_from_ack(
                command,
                acknowledgement,
                server_received_at=(
                    observed - timedelta(seconds=1)
                ),
                policy_intervals=policy,
                source_origin=SourceOrigin.SIMULATED,
            )
        )

        plan[f"MODE-STAGE-{index}"] = observed

    timeline = ResearchModeTimeline(tuple(records))

    def resolve_context(session, record):
        return timeline.resolve(
            device_id=record.expected_device_id,
            zone_id=record.expected_zone,
            observed_at=plan[record.staging_id],
            known_at=record.received_at,
            source_origin=record.source_origin,
        )

    captured = []

    original_extract = (
        PostgresBehavioralFeatureExtractor.extract
    )

    def capture_extract(self, **kwargs):
        features = original_extract(
            self,
            **kwargs,
        )

        captured.append(dict(features))

        return features

    monkeypatch.setattr(
        PostgresBehavioralFeatureExtractor,
        "extract",
        capture_extract,
    )

    runner = build_research_worker(
        lambda: Session(bind=connection),
        ca.certificate,
        context_resolver=resolve_context,
        model_directory=directory,
        expected_bundle_sha256=digest,
        worker_id="dynamic-mode-research-worker",
    )

    results = []

    for index, (_, mode) in enumerate(schedule):
        staging_id = f"MODE-STAGE-{index}"

        envelope = simulator.sign_telemetry(
            packet_id=f"MODE-PACKET-{index}",
            sequence_no=index + 1,
            observed_at=plan[staging_id],
        ).envelope

        stage(
            world,
            json.dumps(envelope).encode(),
            staging_id=staging_id,
        )

        result = runner.process_next(now=now)

        assert result.assessment is not None
        assert result.assessment.mandatory_security_pass

        score = result.assessment.behavioural_score

        assert score is not None
        assert 0.0 <= score <= 1.0

        features = captured[-1]

        assert features["operating_mode"] == mode.value

        assert features["expected_interval_seconds"] == (
            MODE_INTERVALS_SECONDS[mode.value]
        )

        results.append({
            "mode": mode.value,
            "expected_interval": (
                features["expected_interval_seconds"]
            ),
            "actual_interval": features["packet_interval_s"],
            "ml_score": score,
            "routing_status": result.status.value,
        })

    assert len(captured) == 4

    assert counts(world)["c4_behavioral_decisions"] == 4


    # Dynamic mode burst evaluation.
    burst_results = []

    for index in range(5):
        staging_id = f"MODE-BURST-{index}"

        observed = base + timedelta(
            seconds=81 + index
        )

        plan[staging_id] = observed

        envelope = simulator.sign_telemetry(
            packet_id=f"MODE-BURST-PACKET-{index}",
            sequence_no=index + 5,
            observed_at=observed,
        ).envelope

        stage(
            world,
            json.dumps(envelope).encode(),
            staging_id=staging_id,
        )

        result = runner.process_next(now=now)

        assert result.assessment is not None
        assert result.assessment.mandatory_security_pass

        score = result.assessment.behavioural_score

        assert score is not None
        assert 0 <= score <= 1

        features = captured[-1]

        assert features["operating_mode"] == "EMERGENCY"
        assert features["expected_interval_seconds"] == 5.0
        assert features["packet_interval_s"] == 1.0

        burst_results.append({
            "scenario": "BURST_AFTER_MODE_CHANGE",
            "expected_interval": 5.0,
            "actual_interval": 1.0,
            "ml_score": score,
            "routing_status": result.status.value,
        })

    print("===== DYNAMIC MODE BURST RESULTS =====")
    print(json.dumps(burst_results, indent=2))

    assert len(captured) == 9
    assert counts(world)["c4_behavioral_decisions"] == 9

    # An invalid signature must not reach behavioral inference.
    modified = json.loads(make_raw(world))
    modified["signed_fields"]["sequence_no"] += 100

    plan["MODE-TAMPERED"] = now - timedelta(seconds=1)

    stage(
        world,
        json.dumps(modified).encode(),
        staging_id="MODE-TAMPERED",
    )

    rejected = runner.process_next(now=now)

    assert rejected.status is InboxStatus.REJECTED
    assert not rejected.assessment.mandatory_security_pass

    assert len(captured) == 9
    assert counts(world)["c4_behavioral_decisions"] == 9

    print(json.dumps(results, indent=2))
    print("SUCCESS: Dynamic mode context reached ML features.")
    print("Invalid signature excluded from ML: True")
    print("Source origin: SIMULATED")
    print("Production approved: False")

