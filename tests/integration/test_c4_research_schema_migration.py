"""Versioned research-schema migration regression tests.

Exercises ``migrate_research_schema`` against throwaway schemas that
reproduce the pre-1.1 state (all tables except
``c4_c1_delivery_deferrals``, schema_version '1.0').
"""

import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.schema import CreateTable

from components.c4_trust.research_db import (
    C1_DELIVERY_DEFERRALS_DDL,
    C1_DELIVERY_DEFERRALS_INDEX_DDL,
    RESEARCH_TABLE_DDL,
    REQUIRED_TABLES,
    SCHEMA_VERSION,
    initialize_research_schema,
    migrate_research_schema,
    require_local_engine,
    verify_research_schema,
)
from database.evidence_models import ComponentEvidenceRecord
from shared.config.settings import get_settings


@pytest.fixture
def engine():
    engine = create_engine(get_settings().database_url)
    require_local_engine(engine)

    try:
        yield engine
    finally:
        engine.dispose()


def _schema_name() -> str:
    return f"c4_mig_test_{uuid.uuid4().hex}"


def _create_schema(connection, schema: str) -> None:
    connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    connection.exec_driver_sql(
        f'SET LOCAL search_path TO "{schema}", pg_catalog'
    )


def _drop_schema(engine, schema: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(
            f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'
        )


def _build_v1_0_schema(connection, schema: str) -> None:
    """Reproduce the pre-migration schema: every required table and
    structure EXCEPT c4_c1_delivery_deferrals, version '1.0'."""
    _create_schema(connection, schema)

    for ddl in RESEARCH_TABLE_DDL:
        connection.exec_driver_sql(ddl)

    evidence_table = ComponentEvidenceRecord.__table__
    assert evidence_table.schema is None

    connection.exec_driver_sql(
        str(CreateTable(evidence_table).compile(
            dialect=connection.dialect
        ))
    )

    connection.exec_driver_sql("""
        CREATE TABLE c4_c1_delivery_receipts (
            observation_id TEXT PRIMARY KEY
                REFERENCES c4_accepted_telemetry(observation_id),
            c4_assessment_id TEXT NOT NULL,
            processing_reference TEXT NOT NULL,
            acknowledged_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)

    connection.exec_driver_sql("""
        CREATE TABLE c4_research_schema_info (
            purpose TEXT PRIMARY KEY,
            schema_version TEXT NOT NULL
        )
    """)

    connection.execute(
        text("""
            INSERT INTO c4_research_schema_info (
                purpose, schema_version
            ) VALUES ('SIMULATED_RESEARCH_ONLY', '1.0')
        """)
    )


@pytest.fixture
def legacy_schema(engine):
    """A schema in the pre-1.1 state with one preserved row."""
    schema = _schema_name()

    with engine.begin() as connection:
        _build_v1_0_schema(connection, schema)

        connection.execute(text("""
            INSERT INTO c4_devices (device_id, zone_id, enabled)
            VALUES ('DEV-LEGACY', 'Z01', TRUE)
        """))

    yield engine, schema

    _drop_schema(engine, schema)


def _table_exists(connection, schema: str, table: str) -> bool:
    return connection.execute(
        text("""
            SELECT to_regclass(:qualified) IS NOT NULL
        """),
        {"qualified": f"{schema}.{table}"},
    ).scalar_one()


def _index_exists(connection, schema: str, index: str) -> bool:
    return connection.execute(
        text("""
            SELECT EXISTS (
                SELECT 1 FROM pg_indexes
                WHERE schemaname = :schema AND indexname = :index
            )
        """),
        {"schema": schema, "index": index},
    ).scalar_one()


def _schema_version(connection, schema: str) -> str:
    return connection.execute(
        text(f"""
            SELECT schema_version
            FROM "{schema}".c4_research_schema_info
            WHERE purpose = 'SIMULATED_RESEARCH_ONLY'
        """)
    ).scalar_one()


def test_migrate_adds_deferrals_table_and_index(legacy_schema):
    engine, schema = legacy_schema

    with engine.connect() as connection:
        assert not _table_exists(
            connection, schema, "c4_c1_delivery_deferrals"
        )
        assert _schema_version(connection, schema) == "1.0"

    migrate_research_schema(engine, schema=schema)

    with engine.connect() as connection:
        assert _table_exists(
            connection, schema, "c4_c1_delivery_deferrals"
        )
        assert _index_exists(
            connection, schema, "ix_c4_c1_deferrals_due"
        )
        assert _schema_version(connection, schema) == SCHEMA_VERSION

        # Post-migration verification must pass inside the schema.
        connection.exec_driver_sql(
            f'SET search_path TO "{schema}", pg_catalog'
        )
        verify_research_schema(connection, schema=schema)


def test_migrate_is_idempotent(legacy_schema):
    engine, schema = legacy_schema

    migrate_research_schema(engine, schema=schema)
    migrate_research_schema(engine, schema=schema)

    with engine.connect() as connection:
        assert _schema_version(connection, schema) == SCHEMA_VERSION
        assert _table_exists(
            connection, schema, "c4_c1_delivery_deferrals"
        )


def test_migrate_preserves_existing_records(legacy_schema):
    engine, schema = legacy_schema

    migrate_research_schema(engine, schema=schema)

    with engine.connect() as connection:
        device_id = connection.execute(
            text(f"""
                SELECT device_id FROM "{schema}".c4_devices
                WHERE device_id = 'DEV-LEGACY'
            """)
        ).scalar_one()

        assert device_id == "DEV-LEGACY"

        assert connection.execute(
            text(f"""
                SELECT count(*) FROM "{schema}".c4_accepted_telemetry
            """)
        ).scalar_one() == 0


def test_migrate_deferral_table_constraints(legacy_schema):
    """The migrated table enforces status CHECK and PK."""
    engine, schema = legacy_schema

    migrate_research_schema(engine, schema=schema)

    with engine.begin() as connection:
        # Seed an accepted row to satisfy the FK.
        connection.execute(text(f"""
            INSERT INTO "{schema}".c4_accepted_telemetry (
                observation_id, packet_id, device_id, zone_id,
                received_at, telemetry_data, c4_assessment_id,
                c4_outcome, source_origin, created_at
            ) VALUES (
                'obs-1', 'pkt-1', 'DEV-1', 'Z01', now(),
                '{{}}'::jsonb, 'asm-1', 'ACCEPT', 'SIMULATED', now()
            )
        """))

        connection.execute(text(f"""
            INSERT INTO "{schema}".c4_c1_delivery_deferrals (
                observation_id, attempts, status
            ) VALUES ('obs-1', 2, 'DEFERRED')
        """))

        with pytest.raises(Exception):
            connection.execute(text(f"""
                INSERT INTO "{schema}".c4_c1_delivery_deferrals (
                    observation_id, attempts, status
                ) VALUES ('obs-1', 1, 'DEAD_LETTER')
            """))

        with pytest.raises(Exception):
            connection.execute(text(f"""
                INSERT INTO "{schema}".c4_c1_delivery_deferrals (
                    observation_id, attempts, status
                ) VALUES ('obs-1', 1, 'BOGUS')
            """))


def test_migrate_rejects_missing_schema(engine):
    missing = _schema_name()

    try:
        with pytest.raises(RuntimeError, match="does not exist"):
            migrate_research_schema(engine, schema=missing)
    finally:
        _drop_schema(engine, missing)


def test_migrate_rejects_uninitialized_schema(engine):
    schema = _schema_name()

    try:
        with engine.begin() as connection:
            _create_schema(connection, schema)

        with pytest.raises(RuntimeError, match="not initialized"):
            migrate_research_schema(engine, schema=schema)
    finally:
        _drop_schema(engine, schema)


def test_initialize_produces_current_version(engine):
    schema = _schema_name()

    try:
        initialize_research_schema(engine, schema=schema)

        with engine.connect() as connection:
            connection.exec_driver_sql(
                f'SET search_path TO "{schema}", pg_catalog'
            )

            assert _table_exists(
                connection, schema, "c4_c1_delivery_deferrals"
            )
            assert _index_exists(
                connection, schema, "ix_c4_c1_deferrals_due"
            )
            verify_research_schema(connection, schema=schema)
    finally:
        _drop_schema(engine, schema)


@pytest.mark.parametrize(
    "bad",
    ["", "1bad", "has space", "semi;colon", "quote'd"],
)
def test_schema_name_validation(bad):
    from components.c4_trust import research_db

    with pytest.raises(ValueError):
        research_db._validate_schema_name(bad)
