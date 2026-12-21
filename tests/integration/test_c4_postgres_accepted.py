"""PostgreSQL accepted telemetry integration tests."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from components.c4_trust.accepted_telemetry import AcceptedTelemetryError
from components.c4_trust.c1_handoff import PostgresC1HandoffWorker
from components.c4_trust.postgres_accepted import (
    PostgresAcceptedTelemetrySink,
    PostgresAcceptedTelemetryStore,
)
from shared.config.settings import get_settings
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import MeasurementEntry, TelemetryPacket
from shared.enums import (
    C4RoutingOutcome,
    C4TrustLabel,
    ProcessingStatus,
    SourceOrigin,
)

NOW = datetime.now(UTC)


@pytest.fixture
def pg_connection():
    engine = create_engine(get_settings().database_url)

    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("""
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
                """))

            yield connection

    finally:
        engine.dispose()


def make_packet(value=0.42):
    return TelemetryPacket(
        schema_version="1.0",
        packet_id="PKT-1",
        device_id="DEV-1",
        zone_id="Z01",
        boot_id="BOOT-1",
        sequence_no=1,
        observed_at=NOW,
        received_at=NOW,
        source_origin=SourceOrigin.SIMULATED,
        measurements=[
            MeasurementEntry(
                sensor_instance_id="SM-1",
                sensor_type="soil_moisture",
                value=value,
                unit="fraction",
            )
        ],
    )


def make_assessment(packet, outcome="ACCEPT"):
    labels = {
        "ACCEPT": C4TrustLabel.TRUSTED,
        "QUARANTINE": C4TrustLabel.SUSPICIOUS,
        "REJECT": C4TrustLabel.UNTRUSTED,
    }

    return C4TrustAssessment(
        schema_version="1.0",
        assessment_id="ASSESSMENT-1",
        packet_id=packet.packet_id,
        device_id=packet.device_id,
        trust_label=labels[outcome],
        mandatory_security_pass=outcome != "REJECT",
        routing_outcome=C4RoutingOutcome(outcome),
        generated_at=NOW,
    )


def test_postgres_accepted_insert_read(pg_connection):
    packet = make_packet()

    with Session(bind=pg_connection) as session:
        sink = PostgresAcceptedTelemetrySink()

        assert sink.accept(packet, make_assessment(packet), session)
        session.commit()

    with Session(bind=pg_connection) as session:
        store = PostgresAcceptedTelemetryStore(session)

        assert store.count() == 1

        records = store.list_records(
            zone_id="Z01",
            source_origin=SourceOrigin.SIMULATED,
        )

        assert len(records) == 1
        assert records[0].packet_id == packet.packet_id

        assert store.list_records(
            source_origin=SourceOrigin.PHYSICAL_DEMO
        ) == []


@pytest.mark.parametrize("outcome", ["REJECT", "QUARANTINE"])
def test_postgres_accepted_blocks_nonaccept(pg_connection, outcome):
    packet = make_packet()

    with Session(bind=pg_connection) as session:
        sink = PostgresAcceptedTelemetrySink()

        with pytest.raises(AcceptedTelemetryError):
            sink.accept(packet, make_assessment(packet, outcome), session)

        assert PostgresAcceptedTelemetryStore(session).count() == 0


@pytest.mark.parametrize("field", ["device_id", "packet_id"])
def test_postgres_accepted_blocks_identity_mismatch(pg_connection, field):
    packet = make_packet()

    assessment = make_assessment(packet).model_copy(
        update={field: "WRONG-ID"}
    )

    with Session(bind=pg_connection) as session:
        with pytest.raises(AcceptedTelemetryError, match="identity mismatch"):
            PostgresAcceptedTelemetrySink().accept(
                packet, assessment, session
            )


def test_postgres_accepted_idempotency_and_conflict(pg_connection):
    packet = make_packet()

    with Session(bind=pg_connection) as session:
        sink = PostgresAcceptedTelemetrySink()

        assert sink.accept(packet, make_assessment(packet), session)
        assert not sink.accept(packet, make_assessment(packet), session)

        modified_packet = make_packet(value=0.95)

        with pytest.raises(AcceptedTelemetryError, match="content conflict"):
            sink.accept(
                modified_packet,
                make_assessment(modified_packet),
                session,
            )

        assert PostgresAcceptedTelemetryStore(session).count() == 1


def test_postgres_accepted_rollback(pg_connection):
    packet = make_packet()

    with Session(bind=pg_connection) as session:
        PostgresAcceptedTelemetrySink().accept(
            packet, make_assessment(packet), session
        )

        session.rollback()

    with Session(bind=pg_connection) as session:
        assert PostgresAcceptedTelemetryStore(session).count() == 0


def test_postgres_accepted_blocks_duplicate_reason(pg_connection):
    packet = make_packet()

    assessment = make_assessment(packet).model_copy(
        update={"reason_codes": ["DUPLICATE_RETRANSMISSION"]}
    )

    with Session(bind=pg_connection) as session:
        with pytest.raises(AcceptedTelemetryError):
            PostgresAcceptedTelemetrySink().accept(
                packet, assessment, session
            )

        assert PostgresAcceptedTelemetryStore(session).count() == 0


@pytest.fixture
def handoff_connection(pg_connection):
    with pg_connection.begin():
        pg_connection.execute(text("""
            CREATE TEMP TABLE c4_c1_delivery_receipts (
                observation_id TEXT PRIMARY KEY
                    REFERENCES c4_accepted_telemetry(observation_id),
                c4_assessment_id TEXT NOT NULL,
                processing_reference TEXT NOT NULL,
                acknowledged_at TIMESTAMPTZ NOT NULL DEFAULT now()
            ) ON COMMIT PRESERVE ROWS
        """))

        pg_connection.execute(text("""
            CREATE TEMP TABLE c1_test_results (
                observation_id TEXT PRIMARY KEY,
                packet_id TEXT NOT NULL
            ) ON COMMIT PRESERVE ROWS
        """))

    return pg_connection


def stage_for_c1(connection, packet):
    with Session(bind=connection) as session:
        assert PostgresAcceptedTelemetrySink().accept(
            packet,
            make_assessment(packet),
            session,
        )
        session.commit()


def write_c1_result(session, item):
    session.execute(
        text("""
            INSERT INTO c1_test_results (
                observation_id, packet_id
            )
            VALUES (:observation_id, :packet_id)
        """),
        {
            "observation_id": item.observation_id,
            "packet_id": item.packet.packet_id,
        },
    )

    return f"c1-batch-{item.observation_id}"


def handoff_worker(
    connection,
    handler=write_c1_result,
    origin=SourceOrigin.SIMULATED,
):
    return PostgresC1HandoffWorker(
        lambda: Session(bind=connection),
        handler,
        source_origin=origin,
    )


def handoff_counts(connection):
    with Session(bind=connection) as session:
        receipts = session.execute(
            text("SELECT count(*) FROM c4_c1_delivery_receipts")
        ).scalar_one()

        results = session.execute(
            text("SELECT count(*) FROM c1_test_results")
        ).scalar_one()

        return receipts, results


def test_c1_handoff_preserves_packet_and_provenance(
    handoff_connection,
):
    packet = make_packet().model_copy(update={
        "correlation_id": "CORR-1",
        "test_run_id": "RUN-1",
    })

    stage_for_c1(handoff_connection, packet)

    def handler(session, item):
        assert item.packet.packet_id == packet.packet_id
        assert item.packet.measurements == packet.measurements
        assert item.packet.correlation_id == "CORR-1"
        assert item.packet.test_run_id == "RUN-1"
        assert item.c4_assessment_id == "ASSESSMENT-1"

        return write_c1_result(session, item)

    worker = handoff_worker(handoff_connection, handler)

    receipt = worker.process_next()

    assert receipt is not None
    assert receipt.packet_id == packet.packet_id
    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_rolls_back_failed_processing(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    def broken_handler(session, item):
        write_c1_result(session, item)
        raise RuntimeError("C1 processing failed")

    broken = handoff_worker(
        handoff_connection,
        broken_handler,
    )

    with pytest.raises(RuntimeError, match="C1 processing failed"):
        broken.process_next()

    assert handoff_counts(handoff_connection) == (0, 0)

    successful = handoff_worker(handoff_connection)

    assert successful.process_next() is not None
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_requires_processing_reference(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    def invalid_handler(session, item):
        write_c1_result(session, item)
        return ""

    worker = handoff_worker(
        handoff_connection,
        invalid_handler,
    )

    with pytest.raises(ValueError, match="processing reference"):
        worker.process_next()

    assert handoff_counts(handoff_connection) == (0, 0)


def test_c1_handoff_filters_source_origin(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    other_origin = next(
        origin
        for origin in SourceOrigin
        if origin is not SourceOrigin.SIMULATED
    )

    worker = handoff_worker(
        handoff_connection,
        origin=other_origin,
    )

    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)


def test_c1_handoff_processes_oldest_packet_first(
    handoff_connection,
):
    first = make_packet()

    second = first.model_copy(update={
        "packet_id": "PKT-2",
        "received_at": NOW + timedelta(seconds=5),
    })

    stage_for_c1(handoff_connection, second)
    stage_for_c1(handoff_connection, first)

    worker = handoff_worker(handoff_connection)

    assert worker.process_next().packet_id == first.packet_id
    assert worker.process_next().packet_id == second.packet_id
    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (2, 2)


def test_c1_handoff_excludes_invalid_outcome(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    with handoff_connection.begin():
        handoff_connection.execute(text("""
            UPDATE pg_temp.c4_accepted_telemetry
            SET c4_outcome = NULL
        """))

    worker = handoff_worker(handoff_connection)

    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)



# Additional C4-to-C1 handoff regression tests


def test_c1_handoff_preserves_multiple_measurements(handoff_connection):
    original = make_packet()

    packet = original.model_copy(
        update={
            "measurements": [
                MeasurementEntry(
                    sensor_instance_id="SM-1",
                    sensor_type="soil_moisture",
                    raw_value=420,
                    value=0.42,
                    unit="fraction",
                    calibration_version="CAL-1",
                ),
                MeasurementEntry(
                    sensor_instance_id="TEMP-1",
                    sensor_type="temperature",
                    value=27.5,
                    unit="celsius",
                ),
                MeasurementEntry(
                    sensor_instance_id="TILT-1",
                    sensor_type="tilt",
                    value=1.25,
                    unit="degree",
                ),
            ],
            "device_health": original.device_health.model_copy(
                update={"battery_voltage": 3.8}
            ),
            "correlation_id": "MULTI-CORR-1",
            "test_run_id": "MULTI-RUN-1",
        }
    )

    stage_for_c1(handoff_connection, packet)

    def handler(session, item):
        restored = item.packet

        assert restored.packet_id == packet.packet_id
        assert restored.device_id == packet.device_id
        assert restored.zone_id == packet.zone_id
        assert restored.boot_id == packet.boot_id
        assert restored.sequence_no == packet.sequence_no
        assert restored.observed_at == packet.observed_at
        assert restored.received_at == packet.received_at
        assert restored.source_origin == packet.source_origin
        assert restored.correlation_id == packet.correlation_id
        assert restored.test_run_id == packet.test_run_id
        assert restored.measurements == packet.measurements
        assert restored.device_health == packet.device_health
        assert len(restored.measurements) == 3

        return write_c1_result(session, item)

    worker = handoff_worker(handoff_connection, handler)

    assert worker.process_next() is not None
    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_new_worker_does_not_repeat_acknowledged_packet(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    first_worker = handoff_worker(handoff_connection)
    receipt = first_worker.process_next()

    assert receipt is not None

    def unexpected_handler(session, item):
        pytest.fail("Acknowledged packet was delivered again")

    new_worker = handoff_worker(
        handoff_connection,
        unexpected_handler,
    )

    assert new_worker.process_next() is None
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_separates_mixed_source_records(handoff_connection):
    simulated = make_packet()

    synthetic = simulated.model_copy(
        update={
            "packet_id": "PKT-SYNTHETIC-1",
            "source_origin": SourceOrigin.SYNTHETIC,
        }
    )

    stage_for_c1(handoff_connection, simulated)
    stage_for_c1(handoff_connection, synthetic)

    def simulated_handler(session, item):
        assert item.packet.source_origin is SourceOrigin.SIMULATED
        return write_c1_result(session, item)

    simulated_worker = handoff_worker(
        handoff_connection,
        simulated_handler,
        origin=SourceOrigin.SIMULATED,
    )

    receipt = simulated_worker.process_next()

    assert receipt is not None
    assert receipt.packet_id == simulated.packet_id
    assert simulated_worker.process_next() is None
    assert handoff_counts(handoff_connection) == (1, 1)

    def synthetic_handler(session, item):
        assert item.packet.source_origin is SourceOrigin.SYNTHETIC
        return write_c1_result(session, item)

    synthetic_worker = handoff_worker(
        handoff_connection,
        synthetic_handler,
        origin=SourceOrigin.SYNTHETIC,
    )

    receipt = synthetic_worker.process_next()

    assert receipt is not None
    assert receipt.packet_id == synthetic.packet_id
    assert synthetic_worker.process_next() is None
    assert handoff_counts(handoff_connection) == (2, 2)


@pytest.mark.parametrize("invalid_reference", [None, 123, "   "])
def test_c1_handoff_rolls_back_invalid_acknowledgement(
    handoff_connection,
    invalid_reference,
):
    stage_for_c1(handoff_connection, make_packet())

    def handler(session, item):
        write_c1_result(session, item)
        return invalid_reference

    worker = handoff_worker(handoff_connection, handler)

    with pytest.raises(ValueError, match="processing reference"):
        worker.process_next()

    assert handoff_counts(handoff_connection) == (0, 0)

    retry = handoff_worker(handoff_connection)

    assert retry.process_next() is not None
    assert retry.process_next() is None
    assert handoff_counts(handoff_connection) == (1, 1)



@pytest.mark.parametrize(
    "updates",
    [
        {"trust_label": C4TrustLabel.SUSPICIOUS},
        {"trust_label": C4TrustLabel.UNTRUSTED},
        {"processing_status": ProcessingStatus.MODEL_UNAVAILABLE},
        {"reason_codes": ["MODEL_UNAVAILABLE"]},
    ],
)
def test_postgres_accepted_blocks_inconsistent_assessment(
    pg_connection,
    updates,
):
    packet = make_packet()

    # Intentionally inconsistent assessment to test the sink boundary.
    assessment = make_assessment(packet).model_copy(update=updates)

    with Session(bind=pg_connection) as session:
        with pytest.raises(AcceptedTelemetryError):
            PostgresAcceptedTelemetrySink().accept(
                packet,
                assessment,
                session,
            )

        assert PostgresAcceptedTelemetryStore(session).count() == 0
