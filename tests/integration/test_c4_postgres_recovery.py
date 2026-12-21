"""Database integration tests for research recovery authorization."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.postgres_replay import PostgresReplayGuard
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayStatus
from components.c4_trust.research_db import require_local_engine
from components.c4_trust.research_historical_recovery import (
    RESEARCH_HISTORICAL_DDL,
    PostgresResearchHistoricalRecovery,
)
from components.c4_trust.research_recovery import (
    ResearchRecoveryGrant,
    recovery_proof_bytes,
)
from components.c4_trust.research_recovery_store import (
    RESEARCH_RECOVERY_GRANTS_DDL,
    PostgresResearchRecoveryStore,
)
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.config.settings import get_settings
from shared.enums import SourceOrigin


@pytest.fixture
def pg_connection():
    engine = create_engine(get_settings().database_url)

    try:
        with engine.connect() as connection:
            ddl = RESEARCH_RECOVERY_GRANTS_DDL.replace(
                "CREATE TABLE",
                "CREATE TEMP TABLE",
                1,
            )

            with connection.begin():
                connection.exec_driver_sql(
                    ddl + " ON COMMIT PRESERVE ROWS"
                )

            yield connection

    finally:
        engine.dispose()


@pytest.fixture
def recovery_case():
    device_id = "SIM-PG-REC-01"

    ca = CertificateAuthority.generate()
    ca.authorize_device(device_id)

    key = CertificateAuthority.generate_device_key()

    csr = CertificateAuthority.create_csr(
        key, device_id
    )

    certificate = ca.issue_device_certificate(
        csr, device_id
    ).certificate

    registry = DeviceRegistry()
    registry.register_device(device_id, "Z01")
    registry.register_certificate(device_id, certificate)

    verifier = SignatureVerifier(
        CertificateValidator(ca.certificate, registry),
        registry,
    )

    simulator = DeviceSimulator(
        device_id, "Z01", key, certificate
    )

    now = datetime.now(UTC)
    observed = now - timedelta(hours=1)

    envelope = simulator.sign_telemetry(
        packet_id="PG-REC-P03",
        sequence_no=3,
        observed_at=observed,
    ).envelope

    raw = json.dumps(envelope).encode()

    packet = parse_envelope(raw)

    grant = ResearchRecoveryGrant(
        request_id="PG-REC-001",
        device_id=device_id,
        zone_id="Z01",
        boot_id=packet.boot_id,
        sequence_no=3,
        observed_not_before=observed - timedelta(minutes=1),
        observed_not_after=observed + timedelta(minutes=1),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(minutes=5),
    )

    proof = key.sign(
        recovery_proof_bytes(grant, packet),
        ec.ECDSA(hashes.SHA256()),
    )

    return SimpleNamespace(
        grant=grant,
        verifier=verifier,
        certificate=certificate,
        now=now,
        raw=raw,
        proof=proof,
    )


def register(connection, case):
    with Session(bind=connection) as session:
        with session.begin():
            PostgresResearchRecoveryStore(session).register(
                case.grant,
                source_origin=SourceOrigin.SIMULATED,
            )


def consume(session, case, **overrides):
    parameters = {
        "request_id": case.grant.request_id,
        "raw_envelope": case.raw,
        "proof_signature": case.proof,
        "verifier": case.verifier,
        "certificate": case.certificate,
        "at_time": case.now,
        "source_origin": SourceOrigin.SIMULATED,
    }

    parameters.update(overrides)

    return PostgresResearchRecoveryStore(session).consume(
        **parameters
    )


def test_valid_grant_consumed(pg_connection, recovery_case):
    case = recovery_case
    register(pg_connection, case)

    with Session(bind=pg_connection) as session:
        with session.begin():
            receipt = consume(session, case)

            assert receipt is not None
            assert receipt.request_id == case.grant.request_id
            assert receipt.packet_id == "PG-REC-P03"
            assert receipt.sequence_no == 3


def test_duplicate_consumption_rejected(
    pg_connection, recovery_case
):
    case = recovery_case
    register(pg_connection, case)

    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(session, case) is not None

    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(session, case) is None


def test_invalid_proof_does_not_consume_grant(
    pg_connection, recovery_case
):
    case = recovery_case
    register(pg_connection, case)

    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(
                session,
                case,
                proof_signature=b"invalid",
            ) is None

    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(session, case) is not None


def test_unknown_grant_rejected(
    pg_connection, recovery_case
):
    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(
                session,
                recovery_case,
            ) is None


def test_expired_grant_not_consumed(
    pg_connection, recovery_case
):
    case = recovery_case
    register(pg_connection, case)

    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(
                session,
                case,
                at_time=case.grant.expires_at,
            ) is None

            consumed_at = session.execute(
                text("""
                    SELECT consumed_at
                    FROM c4_research_recovery_grants
                    WHERE request_id = :request_id
                """),
                {"request_id": case.grant.request_id},
            ).scalar_one()

            assert consumed_at is None


def test_rollback_restores_unused_grant(
    pg_connection, recovery_case
):
    case = recovery_case
    register(pg_connection, case)

    with Session(bind=pg_connection) as session:
        session.begin()

        assert consume(session, case) is not None

        session.rollback()

    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(session, case) is not None


def test_physical_origin_rejected(
    pg_connection, recovery_case
):
    case = recovery_case
    register(pg_connection, case)

    with Session(bind=pg_connection) as session:
        with session.begin():
            assert consume(
                session,
                case,
                source_origin=SourceOrigin.PHYSICAL_DEMO,
            ) is None

            assert consume(session, case) is not None


def test_receipt_persisted_after_commit(
    pg_connection, recovery_case
):
    case = recovery_case
    register(pg_connection, case)

    with Session(bind=pg_connection) as session:
        with session.begin():
            receipt = consume(session, case)
            assert receipt is not None

    with Session(bind=pg_connection) as session:
        row = session.execute(
            text("""
                SELECT
                    consumed_at,
                    consumed_packet_id,
                    consumed_payload_sha256
                FROM c4_research_recovery_grants
                WHERE request_id = :request_id
            """),
            {"request_id": case.grant.request_id},
        ).mappings().one()

        assert row["consumed_at"] is not None
        assert row["consumed_packet_id"] == receipt.packet_id
        assert row["consumed_payload_sha256"] == receipt.payload_sha256


@pytest.fixture
def historical_connection(pg_connection):
    with pg_connection.begin():
        pg_connection.exec_driver_sql("""
            CREATE TEMP TABLE c4_devices (
                device_id TEXT PRIMARY KEY,
                enabled BOOLEAN NOT NULL
            ) ON COMMIT PRESERVE ROWS
        """)

        pg_connection.exec_driver_sql("""
            CREATE TEMP TABLE c4_replay_packets (
                device_id TEXT NOT NULL,
                packet_id TEXT NOT NULL,
                payload_sha256 CHAR(64) NOT NULL,
                sequence_no NUMERIC(20, 0),
                boot_id TEXT,
                first_seen_at TIMESTAMPTZ DEFAULT now(),
                PRIMARY KEY (device_id, packet_id)
            ) ON COMMIT PRESERVE ROWS
        """)

        pg_connection.exec_driver_sql("""
            CREATE TEMP TABLE c4_replay_sessions (
                device_id TEXT NOT NULL,
                boot_id TEXT NOT NULL,
                last_sequence_no NUMERIC(20, 0) NOT NULL,
                last_packet_id TEXT,
                updated_at TIMESTAMPTZ DEFAULT now(),
                PRIMARY KEY (device_id, boot_id)
            ) ON COMMIT PRESERVE ROWS
        """)

        ddl = RESEARCH_HISTORICAL_DDL.replace(
            "CREATE TABLE",
            "CREATE TEMP TABLE",
            1,
        )

        pg_connection.exec_driver_sql(
            ddl + " ON COMMIT PRESERVE ROWS"
        )

    return pg_connection


def prepare_history(connection, case, sequences=(1, 5)):
    register(connection, case)

    with Session(bind=connection) as session:
        with session.begin():
            session.execute(
                text("""
                    INSERT INTO c4_devices (
                        device_id, enabled
                    )
                    VALUES (:device_id, TRUE)
                """),
                {"device_id": case.grant.device_id},
            )

            guard = PostgresReplayGuard(session)

            for sequence in sequences:
                decision = guard.evaluate(
                    device_id=case.grant.device_id,
                    boot_id=case.grant.boot_id,
                    sequence_no=sequence,
                    packet_id=f"LIVE-{sequence}",
                    payload_sha256="a" * 64,
                )

                assert decision.status is ReplayStatus.ACCEPT_NEW


def recover(session, case, **overrides):
    parameters = {
        "request_id": case.grant.request_id,
        "raw_envelope": case.raw,
        "proof_signature": case.proof,
        "verifier": case.verifier,
        "certificate": case.certificate,
        "at_time": case.now,
        "source_origin": SourceOrigin.SIMULATED,
    }

    parameters.update(overrides)

    return PostgresResearchHistoricalRecovery(
        session
    ).process(**parameters)


def test_historical_gap_recovery_preserves_live_state(
    historical_connection,
    recovery_case,
):
    case = recovery_case

    prepare_history(historical_connection, case)

    with Session(bind=historical_connection) as session:
        with session.begin():
            receipt = recover(session, case)

            assert receipt is not None
            assert receipt.authorization.sequence_no == 3
            assert receipt.live_sequence_no == 5
            assert receipt.recovery_provenance == "LATE_ORIGINAL"

            packet = parse_envelope(case.raw)

            assert receipt.observed_at == packet.observed_at

            latest = session.execute(
                text("""
                    SELECT last_sequence_no
                    FROM c4_replay_sessions
                    WHERE device_id = :device_id
                      AND boot_id = :boot_id
                """),
                {
                    "device_id": case.grant.device_id,
                    "boot_id": case.grant.boot_id,
                },
            ).scalar_one()

            assert latest == 5

            evidence = session.execute(
                text("""
                    SELECT recovery_provenance, observed_at
                    FROM c4_research_historical_recovery
                """)
            ).mappings().one()

            assert evidence["recovery_provenance"] == "LATE_ORIGINAL"
            assert evidence["observed_at"] == packet.observed_at

            next_packet = PostgresReplayGuard(session).evaluate(
                device_id=case.grant.device_id,
                boot_id=case.grant.boot_id,
                sequence_no=6,
                packet_id="LIVE-6",
                payload_sha256="b" * 64,
            )

            assert next_packet.status is ReplayStatus.ACCEPT_NEW


def test_historical_recovery_cannot_repeat(
    historical_connection,
    recovery_case,
):
    case = recovery_case

    prepare_history(historical_connection, case)

    with Session(bind=historical_connection) as session:
        with session.begin():
            assert recover(session, case) is not None

    with Session(bind=historical_connection) as session:
        with session.begin():
            assert recover(session, case) is None

            count = session.execute(
                text("""
                    SELECT count(*)
                    FROM c4_research_historical_recovery
                """)
            ).scalar_one()

            assert count == 1


def test_previously_recorded_sequence_not_recovered(
    historical_connection,
    recovery_case,
):
    case = recovery_case

    prepare_history(
        historical_connection,
        case,
        sequences=(1, 3, 5),
    )

    with Session(bind=historical_connection) as session:
        with session.begin():
            assert recover(session, case) is None

            consumed = session.execute(
                text("""
                    SELECT consumed_at
                    FROM c4_research_recovery_grants
                """)
            ).scalar_one()

            assert consumed is None


def test_unconfirmed_historical_gap_rejected(
    historical_connection,
    recovery_case,
):
    case = recovery_case

    prepare_history(
        historical_connection,
        case,
        sequences=(5,),
    )

    with Session(bind=historical_connection) as session:
        with session.begin():
            assert recover(session, case) is None


def test_unknown_boot_session_rejected(
    historical_connection,
    recovery_case,
):
    case = recovery_case

    prepare_history(
        historical_connection,
        case,
        sequences=(),
    )

    with Session(bind=historical_connection) as session:
        with session.begin():
            assert recover(session, case) is None


def test_invalid_historical_proof_preserves_grant(
    historical_connection,
    recovery_case,
):
    case = recovery_case

    prepare_history(historical_connection, case)

    with Session(bind=historical_connection) as session:
        with session.begin():
            assert recover(
                session,
                case,
                proof_signature=b"invalid-proof",
            ) is None

            assert recover(session, case) is not None


def test_historical_recovery_rollback(
    historical_connection,
    recovery_case,
):
    case = recovery_case

    prepare_history(historical_connection, case)

    with Session(bind=historical_connection) as session:
        session.begin()

        assert recover(session, case) is not None

        session.rollback()

    with Session(bind=historical_connection) as session:
        with session.begin():
            assert recover(session, case) is not None


def test_historical_recovery_requires_temporary_tables(
    pg_connection,
    recovery_case,
):
    with Session(bind=pg_connection) as session:
        with session.begin():
            with pytest.raises(
                RuntimeError,
                match="Connection-local research tables required",
            ):
                recover(session, recovery_case)


def test_concurrent_recovery_grant_consumption(recovery_case):
    case = recovery_case

    engine = create_engine(
        get_settings().database_url
    )

    schema = f"c4_recovery_test_{uuid4().hex}"

    created = False

    barrier = Barrier(2)

    try:
        require_local_engine(engine)

        with Session(bind=engine) as session:
            with session.begin():
                session.execute(
                    text(f'CREATE SCHEMA "{schema}"')
                )

                session.execute(
                    text(
                        f'SET LOCAL search_path TO '
                        f'"{schema}", pg_catalog'
                    )
                )

                session.execute(
                    text(RESEARCH_RECOVERY_GRANTS_DDL)
                )

                PostgresResearchRecoveryStore(session).register(
                    case.grant,
                    source_origin=SourceOrigin.SIMULATED,
                )

        created = True

        def worker():
            with Session(bind=engine) as session:
                with session.begin():
                    session.execute(
                        text(
                            f'SET LOCAL search_path TO '
                            f'"{schema}", pg_catalog'
                        )
                    )

                    session.execute(
                        text("SET LOCAL lock_timeout = '10s'")
                    )

                    barrier.wait(timeout=10)

                    return consume(session, case)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(worker)
                for _ in range(2)
            ]

            results = [
                future.result(timeout=30)
                for future in futures
            ]

        assert sum(
            result is not None
            for result in results
        ) == 1

        with engine.connect() as connection:
            count = connection.execute(
                text(
                    f'SELECT count(*) FROM '
                    f'"{schema}".c4_research_recovery_grants '
                    f'WHERE consumed_at IS NOT NULL'
                )
            ).scalar_one()

            assert count == 1

    finally:
        try:
            if created:
                with engine.begin() as connection:
                    connection.execute(
                        text(
                            f'DROP TABLE '
                            f'"{schema}".c4_research_recovery_grants'
                        )
                    )

                    connection.execute(
                        text(f'DROP SCHEMA "{schema}"')
                    )
        finally:
            engine.dispose()

