"""PostgreSQL accepted telemetry integration tests."""

import uuid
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
            CREATE TEMP TABLE c4_c1_delivery_deferrals (
                observation_id TEXT PRIMARY KEY
                    REFERENCES c4_accepted_telemetry(observation_id),
                attempts INTEGER NOT NULL DEFAULT 0,
                deferred_until TIMESTAMPTZ,
                last_error TEXT,
                status TEXT NOT NULL DEFAULT 'DEFERRED'
                    CHECK (status IN ('DEFERRED', 'DEAD_LETTER')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            ) ON COMMIT PRESERVE ROWS
        """))

        pg_connection.execute(text("""
            CREATE INDEX ix_c4_c1_deferrals_due
                ON pg_temp.c4_c1_delivery_deferrals(status, deferred_until)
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


def deferral_rows(connection):
    with Session(bind=connection) as session:
        return session.execute(
            text("""
                SELECT observation_id, attempts, deferred_until,
                       last_error, status
                FROM c4_c1_delivery_deferrals
                ORDER BY observation_id
            """)
        ).mappings().all()


def test_c1_handoff_defers_failed_processing(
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

    # The failure is recorded as a deferral instead of raising, and
    # the C1-side partial write plus receipt are rolled back.
    assert broken.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)

    deferrals = deferral_rows(handoff_connection)

    assert len(deferrals) == 1
    assert deferrals[0]["attempts"] == 1
    assert deferrals[0]["status"] == "DEFERRED"
    assert deferrals[0]["deferred_until"] is not None
    assert "C1 processing failed" in deferrals[0]["last_error"]

    # The packet is still inside its deferral window: not retried yet.
    assert broken.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)


def test_c1_handoff_retries_deferred_packet(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    calls = {"count": 0}

    def flaky_handler(session, item):
        calls["count"] += 1

        if calls["count"] == 1:
            write_c1_result(session, item)
            raise RuntimeError("transient C1 failure")

        return write_c1_result(session, item)

    worker = handoff_worker(handoff_connection, flaky_handler)

    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)

    deferrals = deferral_rows(handoff_connection)

    assert len(deferrals) == 1
    assert deferrals[0]["attempts"] == 1
    assert deferrals[0]["status"] == "DEFERRED"

    # Still inside the deferral window: skipped, not retried.
    assert worker.process_next() is None
    assert calls["count"] == 1
    assert handoff_counts(handoff_connection) == (0, 0)

    # Move deferred_until into the past -> eligible again.
    with handoff_connection.begin():
        handoff_connection.execute(text("""
            UPDATE pg_temp.c4_c1_delivery_deferrals
            SET deferred_until = :past
        """), {"past": NOW - timedelta(seconds=1)})

    receipt = worker.process_next()

    assert receipt is not None
    assert receipt.packet_id == "PKT-1"
    assert calls["count"] == 2
    assert handoff_counts(handoff_connection) == (1, 1)

    # Successful delivery prevents redelivery; the deferral row
    # remains as history only.
    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_deferral_does_not_block_queue(
    handoff_connection,
):
    """A failing oldest packet must not starve later eligible packets."""
    first = make_packet()

    second = first.model_copy(update={
        "packet_id": "PKT-2",
        "received_at": NOW + timedelta(seconds=5),
    })

    stage_for_c1(handoff_connection, first)
    stage_for_c1(handoff_connection, second)

    delivered = []

    def selective_handler(session, item):
        if item.packet.packet_id == first.packet_id:
            raise RuntimeError("C1 cannot process this packet yet")

        delivered.append(item.packet.packet_id)
        return write_c1_result(session, item)

    worker = handoff_worker(handoff_connection, selective_handler)

    # First call: packet 1 deferred, packet 2 delivered in same call.
    receipt = worker.process_next()

    assert receipt is not None
    assert receipt.packet_id == second.packet_id
    assert delivered == [second.packet_id]
    assert handoff_counts(handoff_connection) == (1, 1)

    deferrals = deferral_rows(handoff_connection)

    assert len(deferrals) == 1
    assert "cannot process" in deferrals[0]["last_error"]

    # Packet 1 stays deferred; nothing else is pending.
    assert worker.process_next() is None


def test_c1_handoff_dead_letters_after_max_attempts(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    def always_broken(session, item):
        raise RuntimeError("permanent C1 failure")

    worker = PostgresC1HandoffWorker(
        lambda: Session(bind=handoff_connection),
        always_broken,
        source_origin=SourceOrigin.SIMULATED,
        max_attempts=3,
        base_backoff_seconds=0,
    )

    for _ in range(3):
        assert worker.process_next() is None

    deferrals = deferral_rows(handoff_connection)

    assert len(deferrals) == 1
    assert deferrals[0]["attempts"] == 3
    assert deferrals[0]["status"] == "DEAD_LETTER"
    assert deferrals[0]["deferred_until"] is None

    # Dead-lettered packets are never selected again; the accepted
    # telemetry record itself is preserved.
    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)

    with Session(bind=handoff_connection) as session:
        assert PostgresAcceptedTelemetryStore(
            session
        ).count() == 1

    # Operator requeue returns the packet to the queue.
    observation_id = deferrals[0]["observation_id"]

    assert worker.requeue(observation_id) is True
    assert worker.requeue(observation_id) is False

    delivered = []

    def recovered_handler(session, item):
        delivered.append(item.packet.packet_id)
        return write_c1_result(session, item)

    recovered = handoff_worker(handoff_connection, recovered_handler)

    assert recovered.process_next() is not None
    assert delivered == ["PKT-1"]
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_list_deferrals(handoff_connection):
    stage_for_c1(handoff_connection, make_packet())

    def broken(session, item):
        raise RuntimeError("boom")

    worker = PostgresC1HandoffWorker(
        lambda: Session(bind=handoff_connection),
        broken,
        source_origin=SourceOrigin.SIMULATED,
    )

    worker.process_next()

    all_deferrals = worker.list_deferrals()

    assert len(all_deferrals) == 1
    assert all_deferrals[0].status == "DEFERRED"
    assert all_deferrals[0].attempts == 1
    assert "boom" in all_deferrals[0].last_error

    assert worker.list_deferrals(status="DEAD_LETTER") == []


def test_c1_handoff_invalid_reference_is_deferred(
    handoff_connection,
):
    stage_for_c1(handoff_connection, make_packet())

    def invalid_handler(session, item):
        write_c1_result(session, item)
        return ""

    worker = handoff_worker(handoff_connection, invalid_handler)

    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)

    deferrals = deferral_rows(handoff_connection)

    assert len(deferrals) == 1
    assert "processing reference" in deferrals[0]["last_error"]

    with handoff_connection.begin():
        handoff_connection.execute(text("""
            UPDATE pg_temp.c4_c1_delivery_deferrals
            SET deferred_until = :past
        """), {"past": NOW - timedelta(seconds=1)})

    retry = handoff_worker(handoff_connection)

    assert retry.process_next() is not None
    assert retry.process_next() is None
    assert handoff_counts(handoff_connection) == (1, 1)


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
def test_c1_handoff_defers_invalid_acknowledgement(
    handoff_connection,
    invalid_reference,
):
    stage_for_c1(handoff_connection, make_packet())

    def handler(session, item):
        write_c1_result(session, item)
        return invalid_reference

    worker = handoff_worker(handoff_connection, handler)

    assert worker.process_next() is None
    assert handoff_counts(handoff_connection) == (0, 0)

    assert len(deferral_rows(handoff_connection)) == 1

    with handoff_connection.begin():
        handoff_connection.execute(text("""
            UPDATE pg_temp.c4_c1_delivery_deferrals
            SET deferred_until = :past
        """), {"past": NOW - timedelta(seconds=1)})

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


# ---------------------------------------------------------------------------
# C1-reported regression: rainfall/context packets and queue blocking
# ---------------------------------------------------------------------------


def make_rainfall_packet():
    return make_packet().model_copy(update={
        "measurements": [
            MeasurementEntry(
                sensor_instance_id="RAIN-1",
                sensor_type="rainfall",
                value=4.2,
                unit="mm",
            )
        ],
    })


def test_c1_handoff_delivers_rainfall_only_packet(
    handoff_connection,
):
    """Rainfall-only accepted packets are delivered intact for
    environmental context — never filtered or discarded by C4."""
    packet = make_rainfall_packet()

    stage_for_c1(handoff_connection, packet)

    seen = {}

    def handler(session, item):
        seen["measurements"] = item.packet.measurements
        return write_c1_result(session, item)

    worker = handoff_worker(handoff_connection, handler)

    receipt = worker.process_next()

    assert receipt is not None
    assert len(seen["measurements"]) == 1
    assert seen["measurements"][0].sensor_type == "rainfall"
    assert seen["measurements"][0].value == 4.2
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_mixed_rainfall_moisture_preserved(
    handoff_connection,
):
    """Mixed packets keep every measurement; C1 decides eligibility."""
    packet = make_packet().model_copy(update={
        "measurements": [
            MeasurementEntry(
                sensor_instance_id="RAIN-1",
                sensor_type="rainfall",
                value=4.2,
                unit="mm",
            ),
            MeasurementEntry(
                sensor_instance_id="SM-1",
                sensor_type="soil_moisture",
                value=0.42,
                unit="fraction",
            ),
            MeasurementEntry(
                sensor_instance_id="TILT-1",
                sensor_type="tilt",
                value=1.25,
                unit="degree",
            ),
        ],
    })

    stage_for_c1(handoff_connection, packet)

    seen = {}

    def handler(session, item):
        seen["types"] = [
            m.sensor_type for m in item.packet.measurements
        ]
        return write_c1_result(session, item)

    worker = handoff_worker(handoff_connection, handler)

    assert worker.process_next() is not None
    assert seen["types"] == ["rainfall", "soil_moisture", "tilt"]
    assert handoff_counts(handoff_connection) == (1, 1)


def test_c1_handoff_rainfall_only_does_not_block_moisture(
    handoff_connection,
):
    """Even if C1's processor rejects rainfall-only packets, the
    deferral mechanism lets the following moisture packet through."""
    rain = make_rainfall_packet()

    moist = make_packet().model_copy(update={
        "packet_id": "PKT-MOIST-1",
        "received_at": NOW + timedelta(seconds=5),
    })

    stage_for_c1(handoff_connection, rain)
    stage_for_c1(handoff_connection, moist)

    delivered = []

    def handler(session, item):
        types = {m.sensor_type for m in item.packet.measurements}

        if types == {"rainfall"}:
            raise RuntimeError("missing retry pin for context packet")

        delivered.append(item.packet.packet_id)
        return write_c1_result(session, item)

    worker = handoff_worker(handoff_connection, handler)

    receipt = worker.process_next()

    assert receipt is not None
    assert receipt.packet_id == "PKT-MOIST-1"
    assert delivered == ["PKT-MOIST-1"]
    assert handoff_counts(handoff_connection) == (1, 1)

    # The rainfall packet remains accepted and deferred — preserved,
    # not discarded — and becomes eligible again after backoff.
    assert worker.process_next() is None

    with Session(bind=handoff_connection) as session:
        assert PostgresAcceptedTelemetryStore(
            session
        ).count() == 2


# ---------------------------------------------------------------------------
# Concurrency: two connections, real tables in an isolated schema
# ---------------------------------------------------------------------------

HANDOFF_SCHEMA_DDL = (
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
    CREATE TABLE c4_c1_delivery_receipts (
        observation_id TEXT PRIMARY KEY
            REFERENCES c4_accepted_telemetry(observation_id),
        c4_assessment_id TEXT NOT NULL,
        processing_reference TEXT NOT NULL,
        acknowledged_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE c4_c1_delivery_deferrals (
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
    """,
    """
    CREATE TABLE c1_test_results (
        observation_id TEXT PRIMARY KEY,
        packet_id TEXT NOT NULL
    )
    """,
)


@pytest.fixture
def handoff_schema():
    """Two independent connections sharing real tables in a
    throwaway schema — required for true row-lock concurrency tests."""
    engine = create_engine(get_settings().database_url)
    schema = f"c4_test_{uuid.uuid4().hex}"
    connections = []

    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                f'CREATE SCHEMA "{schema}"'
            )

        with engine.connect() as setup:
            setup.exec_driver_sql(
                f'SET search_path TO "{schema}", pg_catalog'
            )

            for ddl in HANDOFF_SCHEMA_DDL:
                setup.execute(text(ddl))

            setup.commit()

        for _ in range(2):
            connection = engine.connect()
            connection.exec_driver_sql(
                f'SET search_path TO "{schema}", pg_catalog'
            )
            connection.commit()
            connections.append(connection)

        yield connections

    finally:
        for connection in connections:
            connection.close()

        with engine.begin() as connection:
            connection.exec_driver_sql(
                f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'
            )

        engine.dispose()


def stage_on_connection(connection, packet):
    with Session(bind=connection) as session:
        assert PostgresAcceptedTelemetrySink().accept(
            packet,
            make_assessment(packet),
            session,
        )
        session.commit()


def schema_worker(connection, handler=None, **kwargs):
    if handler is None:
        handler = write_c1_result

    return PostgresC1HandoffWorker(
        lambda: Session(bind=connection),
        handler,
        source_origin=SourceOrigin.SIMULATED,
        **kwargs,
    )


def test_c1_handoff_concurrent_workers_skip_locked(
    handoff_schema,
):
    """A row locked by one worker is skipped, not double-processed."""
    first, second = handoff_schema

    packet_one = make_packet()
    packet_two = packet_one.model_copy(update={
        "packet_id": "PKT-2",
        "received_at": NOW + timedelta(seconds=5),
    })

    stage_on_connection(first, packet_one)
    stage_on_connection(first, packet_two)

    delivered = []

    def handler(session, item):
        delivered.append(item.packet.packet_id)
        return write_c1_result(session, item)

    # First connection holds a FOR UPDATE lock on the oldest row,
    # simulating a worker mid-delivery.
    first.begin()
    first.execute(text("""
        SELECT observation_id
        FROM c4_accepted_telemetry
        ORDER BY received_at, packet_id
        LIMIT 1
        FOR UPDATE
    """)).scalar_one()

    worker_second = schema_worker(second, handler)

    receipt = worker_second.process_next()

    # The locked oldest packet is skipped; the next eligible one
    # is delivered by the second worker.
    assert receipt is not None
    assert receipt.packet_id == "PKT-2"
    assert delivered == ["PKT-2"]

    first.rollback()

    worker_first = schema_worker(first, handler)

    receipt = worker_first.process_next()

    assert receipt is not None
    assert receipt.packet_id == "PKT-1"
    assert delivered == ["PKT-2", "PKT-1"]

    # Both packets delivered exactly once across the two workers.
    assert worker_first.process_next() is None
    assert worker_second.process_next() is None
    assert sorted(delivered) == ["PKT-1", "PKT-2"]


def test_c1_handoff_concurrent_failure_deferral_is_safe(
    handoff_schema,
):
    """A committed deferral is visible to a second worker, which can
    then retry the packet exactly once."""
    first, second = handoff_schema

    stage_on_connection(first, make_packet())

    calls = {"count": 0}

    def flaky(session, item):
        calls["count"] += 1
        raise RuntimeError("controlled failure")

    worker = schema_worker(first, flaky)

    assert worker.process_next() is None
    assert calls["count"] == 1

    # Expire the deferral window, then a worker on a second
    # connection sees the packet as eligible and retries it.
    with first.begin():
        first.execute(text("""
            UPDATE c4_c1_delivery_deferrals
            SET deferred_until = :past
        """), {"past": NOW - timedelta(seconds=1)})

    recovered = schema_worker(second, write_c1_result)

    receipt = recovered.process_next()

    assert receipt is not None
    assert receipt.packet_id == "PKT-1"
    assert calls["count"] == 1

