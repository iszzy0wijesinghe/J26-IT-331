"""PostgreSQL behavioral decision persistence tests."""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from components.c4_trust.behavioral_decisions import (
    BehavioralDecision,
    BehavioralDecisionConflict,
)
from components.c4_trust.postgres_behavioral_decisions import (
    PostgresBehavioralDecisionStore,
)
from shared.config.settings import get_settings

DIGEST = "a" * 64
NORMAL = BehavioralDecision(0.1, "model-v1", False, 0.5)
SUSPICIOUS = BehavioralDecision(0.9, "model-v1", False, 0.5)


@pytest.fixture
def pg_connection():
    engine = create_engine(get_settings().database_url)

    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("""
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
                """))

            yield connection

    finally:
        engine.dispose()


def test_decision_survives_new_session(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        store.save("DEV-1", "P1", DIGEST, NORMAL)
        session.commit()

    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        assert store.load("DEV-1", "P1", DIGEST) == NORMAL


def test_identical_decision_is_idempotent(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        store.save("DEV-1", "P1", DIGEST, NORMAL)
        store.save("DEV-1", "P1", DIGEST, NORMAL)

        count = session.execute(
            text("SELECT count(*) FROM c4_behavioral_decisions")
        ).scalar_one()

        assert count == 1


def test_original_decision_cannot_be_overwritten(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        store.save("DEV-1", "P1", DIGEST, NORMAL)

        with pytest.raises(BehavioralDecisionConflict):
            store.save("DEV-1", "P1", DIGEST, SUSPICIOUS)

        assert store.load("DEV-1", "P1", DIGEST) == NORMAL


def test_conflicting_payload_is_rejected(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        store.save("DEV-1", "P1", DIGEST, NORMAL)

        with pytest.raises(BehavioralDecisionConflict):
            store.load("DEV-1", "P1", "b" * 64)


def test_decision_rollback(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        store.save("DEV-1", "P1", DIGEST, NORMAL)
        session.rollback()

    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        assert store.load("DEV-1", "P1", DIGEST) is None


def test_model_unavailability_is_persisted(pg_connection):
    decision = BehavioralDecision(None, None, True, 0.5)

    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)
        store.save("DEV-1", "P1", DIGEST, decision)

        assert store.load("DEV-1", "P1", DIGEST) == decision


def test_device_decisions_are_isolated(pg_connection):
    with Session(bind=pg_connection) as session:
        store = PostgresBehavioralDecisionStore(session)

        store.save("DEV-1", "P1", DIGEST, NORMAL)
        store.save("DEV-2", "P1", DIGEST, SUSPICIOUS)

        assert store.load("DEV-1", "P1", DIGEST) == NORMAL
        assert store.load("DEV-2", "P1", DIGEST) == SUSPICIOUS
