"""PostgreSQL behavioral state persistence tests."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from components.c4_trust.postgres_behavioral import (
    PostgresBehavioralFeatureExtractor,
)
from shared.config.settings import get_settings

NOW = datetime.now(UTC)


@pytest.fixture
def pg_connection():
    engine = create_engine(get_settings().database_url)

    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("""
                    CREATE TEMP TABLE c4_devices (
                        device_id TEXT PRIMARY KEY,
                        enabled BOOLEAN NOT NULL
                    ) ON COMMIT PRESERVE ROWS
                """))

                connection.execute(text("""
                    CREATE TEMP TABLE c4_behavioral_state (
                        device_id TEXT PRIMARY KEY,
                        state JSONB NOT NULL,
                        updated_at TIMESTAMPTZ DEFAULT now()
                    ) ON COMMIT PRESERVE ROWS
                """))

                connection.execute(text("""
                    INSERT INTO c4_devices
                    VALUES ('DEV-1', TRUE), ('DEV-2', TRUE)
                """))

            yield connection

    finally:
        engine.dispose()


def extract(
    session,
    seconds,
    *,
    device_id="DEV-1",
    boot_id="BOOT-1",
    battery=4.0,
):
    return PostgresBehavioralFeatureExtractor(session).extract(
        device_id=device_id,
        observed_at=NOW + timedelta(seconds=seconds),
        boot_id=boot_id,
        packet_size_bytes=100,
        operating_mode="IDLE",
        expected_interval_seconds=300,
        rssi_dbm=-70.0,
        snr_db=10.0,
        device_health={"battery_voltage": battery},
    )


def test_postgres_behavioral_history_survives_new_session(pg_connection):
    with Session(bind=pg_connection) as session:
        first = extract(session, 0)
        assert first["packet_interval_s"] is None
        session.commit()

    with Session(bind=pg_connection) as session:
        second = extract(session, 300, battery=3.9)

        assert second["packet_interval_s"] == 300
        assert second["battery_voltage_delta"] == pytest.approx(-0.1)


def test_postgres_behavioral_history_rollback(pg_connection):
    with Session(bind=pg_connection) as session:
        extract(session, 0)
        session.commit()

    with Session(bind=pg_connection) as session:
        extract(session, 300)
        session.rollback()

    with Session(bind=pg_connection) as session:
        result = extract(session, 600)

        assert result["packet_interval_s"] == 600


def test_postgres_behavioral_device_isolation(pg_connection):
    with Session(bind=pg_connection) as session:
        extract(session, 0, device_id="DEV-1")

        result = extract(session, 300, device_id="DEV-2")

        assert result["packet_interval_s"] is None


def test_postgres_behavioral_boot_reset(pg_connection):
    with Session(bind=pg_connection) as session:
        extract(session, 0, boot_id="BOOT-1")

        result = extract(session, 300, boot_id="BOOT-2")

        assert result["packet_interval_s"] is None


def test_postgres_behavioral_blocks_out_of_order_update(pg_connection):
    with Session(bind=pg_connection) as session:
        extract(session, 300)

        with pytest.raises(ValueError, match="Out-of-order"):
            extract(session, 0)

        result = extract(session, 600)

        assert result["packet_interval_s"] == 300
