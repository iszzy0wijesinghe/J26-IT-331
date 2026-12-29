"""Local research-only PostgreSQL schema initialization."""

from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.schema import CreateTable

from database.evidence_models import ComponentEvidenceRecord
from shared.config.settings import get_settings

SCHEMA = "c4_research_local"
SCHEMA_VERSION = "1.1"

C1_DELIVERY_RECEIPTS_DDL = """
    CREATE TABLE c4_c1_delivery_receipts (
        observation_id TEXT PRIMARY KEY
            REFERENCES c4_accepted_telemetry(observation_id),
        c4_assessment_id TEXT NOT NULL,
        processing_reference TEXT NOT NULL,
        acknowledged_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
"""

C1_DELIVERY_DEFERRALS_DDL = """
    CREATE TABLE IF NOT EXISTS c4_c1_delivery_deferrals (
        observation_id TEXT PRIMARY KEY
            REFERENCES c4_accepted_telemetry(observation_id),
        attempts INTEGER NOT NULL DEFAULT 0,
        deferred_until TIMESTAMPTZ,
        last_error TEXT,
        status TEXT NOT NULL DEFAULT 'DEFERRED'
            CHECK (status IN ('DEFERRED', 'DEAD_LETTER')),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
"""

C1_DELIVERY_DEFERRALS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS ix_c4_c1_deferrals_due
        ON c4_c1_delivery_deferrals(status, deferred_until)
"""

# Ordered, versioned migrations. Each entry applies only when its
# version is newer than the recorded schema_version. All DDL uses
# IF NOT EXISTS so re-application is idempotent.
SCHEMA_MIGRATIONS = (
    (
        "1.1",
        (
            C1_DELIVERY_DEFERRALS_DDL,
            C1_DELIVERY_DEFERRALS_INDEX_DDL,
        ),
    ),
)


RESEARCH_TABLE_DDL = (
    """
    CREATE TABLE c4_devices (
        device_id VARCHAR(128) PRIMARY KEY,
        zone_id VARCHAR(128) NOT NULL,
        enabled BOOLEAN NOT NULL,
        registered_at TIMESTAMPTZ DEFAULT now(),
        disabled_at TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE c4_device_certificates (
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
    )
    """,
    """
    CREATE TABLE c4_replay_packets (
        device_id VARCHAR(128) NOT NULL,
        packet_id VARCHAR(256) NOT NULL,
        payload_sha256 CHAR(64) NOT NULL,
        sequence_no NUMERIC(20, 0),
        boot_id VARCHAR(128),
        first_seen_at TIMESTAMPTZ DEFAULT now(),
        PRIMARY KEY (device_id, packet_id)
    )
    """,
    """
    CREATE TABLE c4_replay_sessions (
        device_id VARCHAR(128) NOT NULL,
        boot_id VARCHAR(128) NOT NULL,
        last_sequence_no NUMERIC(20, 0) NOT NULL,
        last_packet_id VARCHAR(256),
        updated_at TIMESTAMPTZ DEFAULT now(),
        PRIMARY KEY (device_id, boot_id)
    )
    """,
    """
    CREATE TABLE c4_behavioral_state (
        device_id TEXT PRIMARY KEY,
        state JSONB NOT NULL,
        updated_at TIMESTAMPTZ DEFAULT now()
    )
    """,
    """
    CREATE TABLE c4_behavioral_decisions (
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
    )
    """,
    """
    CREATE TABLE c4_accepted_telemetry (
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
    )
    """,
    """
    CREATE TABLE c4_ingest_inbox (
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
    )
    """,
)



REQUIRED_TABLES = (
    "c4_devices",
    "c4_device_certificates",
    "c4_replay_packets",
    "c4_replay_sessions",
    "c4_behavioral_state",
    "c4_behavioral_decisions",
    "c4_ingest_inbox",
    "c4_accepted_telemetry",
    "c4_c1_delivery_receipts",
    "c4_c1_delivery_deferrals",
    "component_evidence_events",
    "c4_research_schema_info",
)


def require_local_engine(engine: Engine) -> None:
    if (
        engine.dialect.name != "postgresql"
        or engine.url.host not in (
            "localhost", "127.0.0.1", "::1"
        )
    ):
        raise RuntimeError("Local PostgreSQL database required")


def _validate_schema_name(schema: str) -> None:
    if not schema or not all(
        c.isalnum() or c == "_" for c in schema
    ) or schema[0].isdigit():
        raise ValueError("Invalid research schema name")


def _schema_version_key(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError as exc:
        raise RuntimeError(
            f"Unrecognized research schema version: {version}"
        ) from exc


def verify_research_schema(
    connection: Connection,
    *,
    schema: str = SCHEMA,
) -> None:
    _validate_schema_name(schema)

    current = connection.execute(
        text("SELECT current_schema()")
    ).scalar_one()

    if current != schema:
        raise RuntimeError("Incorrect C4 research schema")

    for table in REQUIRED_TABLES:
        matches = connection.execute(
            text("""
                SELECT to_regclass(:name) =
                       to_regclass(:qualified)
            """),
            {
                "name": table,
                "qualified": f"{schema}.{table}",
            },
        ).scalar_one()

        if matches is not True:
            raise RuntimeError(
                f"Research table missing or incorrectly resolved: {table}"
            )

    version = connection.execute(
        text("""
            SELECT schema_version
            FROM c4_research_schema_info
            WHERE purpose = 'SIMULATED_RESEARCH_ONLY'
        """)
    ).scalar_one()

    if version != SCHEMA_VERSION:
        raise RuntimeError("Incorrect research schema version")


def initialize_research_schema(
    engine: Engine,
    *,
    schema: str = SCHEMA,
) -> None:
    require_local_engine(engine)
    _validate_schema_name(schema)

    with engine.begin() as connection:
        if inspect(connection).has_schema(schema):
            raise RuntimeError(
                "Research schema already exists. No overwrite performed."
            )

        connection.exec_driver_sql(
            f'CREATE SCHEMA "{schema}"'
        )

        connection.exec_driver_sql(
            f'SET LOCAL search_path TO "{schema}", pg_catalog'
        )

        for ddl in RESEARCH_TABLE_DDL:
            connection.exec_driver_sql(ddl)

        evidence_table = ComponentEvidenceRecord.__table__

        if evidence_table.schema is not None:
            raise RuntimeError("Unexpected shared evidence schema")

        connection.execute(CreateTable(evidence_table))

        connection.execute(text(C1_DELIVERY_RECEIPTS_DDL))
        connection.execute(text(C1_DELIVERY_DEFERRALS_DDL))
        connection.execute(text(C1_DELIVERY_DEFERRALS_INDEX_DDL))

        connection.execute(text("""
            CREATE TABLE c4_research_schema_info (
                purpose TEXT PRIMARY KEY,
                schema_version TEXT NOT NULL
            )
        """))

        connection.execute(
            text("""
                INSERT INTO c4_research_schema_info (
                    purpose, schema_version
                )
                VALUES (
                    'SIMULATED_RESEARCH_ONLY', :version
                )
            """),
            {"version": SCHEMA_VERSION},
        )

        verify_research_schema(connection, schema=schema)


def migrate_research_schema(
    engine: Engine,
    *,
    schema: str = SCHEMA,
) -> None:
    """Apply pending versioned migrations to an existing research schema.

    Runs in a single transaction: pending migration DDL, the
    ``c4_research_schema_info`` version bump and the post-migration
    verification commit or roll back together. Re-running is safe —
    already-applied versions are skipped and all migration DDL is
    idempotent (``IF NOT EXISTS``).
    """
    require_local_engine(engine)
    _validate_schema_name(schema)

    with engine.begin() as connection:
        if not inspect(connection).has_schema(schema):
            raise RuntimeError(
                "Research schema does not exist. "
                "Run initialize first."
            )

        connection.exec_driver_sql(
            f'SET LOCAL search_path TO "{schema}", pg_catalog'
        )

        initialized = connection.execute(
            text(
                "SELECT to_regclass("
                "'c4_research_schema_info') IS NOT NULL"
            )
        ).scalar_one()

        if not initialized:
            raise RuntimeError(
                "Research schema is not initialized "
                "(c4_research_schema_info missing)"
            )

        current_version = connection.execute(
            text("""
                SELECT schema_version
                FROM c4_research_schema_info
                WHERE purpose = 'SIMULATED_RESEARCH_ONLY'
            """)
        ).scalar_one()

        current_key = _schema_version_key(current_version)

        applied = []

        for version, statements in SCHEMA_MIGRATIONS:
            if _schema_version_key(version) <= current_key:
                continue

            for statement in statements:
                connection.exec_driver_sql(statement)

            connection.execute(
                text("""
                    UPDATE c4_research_schema_info
                    SET schema_version = :version
                    WHERE purpose = 'SIMULATED_RESEARCH_ONLY'
                """),
                {"version": version},
            )

            applied.append(version)
            current_key = _schema_version_key(version)

        verify_research_schema(connection, schema=schema)

        print(
            f"Schema {schema}: {current_version} -> "
            f"{SCHEMA_VERSION}"
            + (
                f" (applied: {', '.join(applied)})"
                if applied
                else " (already up to date)"
            )
        )


def main() -> None:
    import sys

    engine = create_engine(get_settings().database_url)

    try:
        command = sys.argv[1] if len(sys.argv) > 1 else "init"

        if command == "migrate":
            migrate_research_schema(engine)
            print("SUCCESS: C4 research schema migrated.")
        elif command == "init":
            initialize_research_schema(engine)
            print("SUCCESS: C4 research schema initialized.")
        else:
            raise SystemExit(
                "Usage: python -m components.c4_trust.research_db "
                "[init|migrate]"
            )

        print(f"Schema: {SCHEMA}")
        print("Production approved: False")
        print("Shared public schema unchanged.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
