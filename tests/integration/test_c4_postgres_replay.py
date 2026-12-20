"""PostgreSQL replay tests using connection-local temporary tables."""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from components.c4_trust.postgres_replay import PostgresReplayGuard
from components.c4_trust.replay_guard import ReplayStatus
from shared.config.settings import get_settings


@pytest.fixture
def pg_connection():
    engine = create_engine(get_settings().database_url)

    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("""
                    CREATE TEMP TABLE c4_devices (
                        device_id VARCHAR(128) PRIMARY KEY,
                        enabled BOOLEAN NOT NULL
                    ) ON COMMIT PRESERVE ROWS
                """))

                connection.execute(text("""
                    CREATE TEMP TABLE c4_replay_packets (
                        device_id VARCHAR(128) NOT NULL,
                        packet_id VARCHAR(256) NOT NULL,
                        payload_sha256 CHAR(64) NOT NULL,
                        sequence_no NUMERIC(20, 0),
                        boot_id VARCHAR(128),
                        first_seen_at TIMESTAMPTZ DEFAULT now(),
                        PRIMARY KEY (device_id, packet_id)
                    ) ON COMMIT PRESERVE ROWS
                """))

                connection.execute(text("""
                    CREATE TEMP TABLE c4_replay_sessions (
                        device_id VARCHAR(128) NOT NULL,
                        boot_id VARCHAR(128) NOT NULL,
                        last_sequence_no NUMERIC(20, 0) NOT NULL,
                        last_packet_id VARCHAR(256),
                        updated_at TIMESTAMPTZ DEFAULT now(),
                        PRIMARY KEY (device_id, boot_id)
                    ) ON COMMIT PRESERVE ROWS
                """))

                connection.execute(text("""
                    INSERT INTO c4_devices (device_id, enabled)
                    VALUES ('DEV-1', TRUE), ('DISABLED-1', FALSE)
                """))

            yield connection

    finally:
        engine.dispose()


def evaluate(
    session,
    packet_id,
    sequence_no,
    *,
    boot_id="BOOT-1",
    digest="a" * 64,
    device_id="DEV-1",
):
    return PostgresReplayGuard(session).evaluate(
        device_id=device_id,
        boot_id=boot_id,
        sequence_no=sequence_no,
        packet_id=packet_id,
        payload_sha256=digest,
    )


def test_postgres_replay_and_duplicate(pg_connection):
    with Session(bind=pg_connection) as session:
        assert evaluate(session, "P1", 1).status is ReplayStatus.ACCEPT_NEW

        duplicate = evaluate(session, "P1", 1)
        assert duplicate.status is ReplayStatus.DUPLICATE_IDEMPOTENT

        conflict = evaluate(session, "P1", 1, digest="b" * 64)
        assert conflict.status is ReplayStatus.REJECT_REPLAY
        assert "REPLAY_PACKET_ID_CONFLICT" in conflict.reason_codes


def test_postgres_sequence_survives_new_session(pg_connection):
    with Session(bind=pg_connection) as session:
        assert evaluate(session, "P1", 10).status is ReplayStatus.ACCEPT_NEW
        session.commit()

    with Session(bind=pg_connection) as session:
        result = evaluate(session, "P2", 9)
        assert result.status is ReplayStatus.REJECT_REPLAY
        assert "REPLAY_SEQUENCE_REUSE" in result.reason_codes


def test_postgres_rollback_does_not_consume_packet(pg_connection):
    with Session(bind=pg_connection) as session:
        assert evaluate(session, "P1", 1).status is ReplayStatus.ACCEPT_NEW
        session.rollback()

    with Session(bind=pg_connection) as session:
        assert evaluate(session, "P1", 1).status is ReplayStatus.ACCEPT_NEW


def test_postgres_new_boot_session(pg_connection):
    with Session(bind=pg_connection) as session:
        assert evaluate(session, "P1", 10).status is ReplayStatus.ACCEPT_NEW

        reset = evaluate(session, "P2", 1, boot_id="BOOT-2")

        assert reset.status is ReplayStatus.ACCEPT_NEW
        assert "SESSION_RESET" in reset.reason_codes


def test_postgres_disabled_device_rejected(pg_connection):
    with Session(bind=pg_connection) as session:
        result = evaluate(
            session,
            "P1",
            1,
            device_id="DISABLED-1",
        )

        assert result.status is ReplayStatus.REJECT_REPLAY
        assert "REPLAY_DEVICE_NOT_ACTIVE" in result.reason_codes


def test_postgres_supports_full_unsigned_sequence(pg_connection):
    with Session(bind=pg_connection) as session:
        result = evaluate(session, "P1", (1 << 64) - 1)

        assert result.status is ReplayStatus.ACCEPT_NEW

        invalid = evaluate(session, "P2", 1 << 64)

        assert invalid.status is ReplayStatus.REJECT_REPLAY
        assert "REPLAY_INVALID_INPUT" in invalid.reason_codes
