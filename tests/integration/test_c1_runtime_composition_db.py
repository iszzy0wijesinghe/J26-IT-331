"""Disposable databases only. SQLite exercises real callback/model, fake queue.
PostgreSQL additionally uses the actual C4 worker and receipt store.
"""

import json
import os
import runpy
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from components.c1_credibility import assessment_persistence as ap
from components.c1_credibility import context_provider as cp
from components.c1_credibility import downstream_eligibility as de
from components.c1_credibility import handoff_processor as hp
from components.c1_credibility import runtime_integration as ri
from shared.enums import RecoveryProvenance, SourceOrigin

UNIT = Path(__file__).parents[1] / "unit" / "test_c1_runtime_integration.py"
U = runpy.run_path(str(UNIT))
F = U["F"]


def table_fixture():
    from sqlalchemy import Column, MetaData, String, Table, Text

    return Table(
        "fixture_c1_decisions",
        MetaData(),
        Column("oid", String, primary_key=True),
        Column("aid", String, unique=True, nullable=False),
        Column("ref", String, nullable=False),
        Column("body", Text, nullable=False),
    )


def models(table):
    from database.evidence_models import ComponentEvidenceRecord
    from database.models import SensorObservationRecord, TelemetryPacketRecord

    return (
        TelemetryPacketRecord.__table__,
        SensorObservationRecord.__table__,
        ComponentEvidenceRecord.__table__,
        table,
    )


def compose(factory, plan, table):
    pin = ap.plan_digest(plan)  # test-only independently retained snapshot pin
    return ri.compose_runtime(
        session_factory=factory,
        plan_source=cp.InMemoryPlanSource((plan,)),
        pin_lookup=lambda s, key: pin if key == plan.target.packet.packet_id else None,
        store=ap.SQLStore(*table.c),
        model_directory=Path(os.environ["C1_XGB_ARTIFACT_DIR"]),
        origin=SourceOrigin.SIMULATED,
        test_run_id="demo",
    )


def plan_with_manifest():
    return replace(
        F["scenario"](),
        manifest_json=(
            Path(os.environ["C1_XGB_ARTIFACT_DIR"]) / "c1_xgboost_v2_realistic_manifest.json"
        ).read_text(),
    )


def inspect_results(s, table, plan):
    from sqlalchemy import select

    from apps.observability.read import get_dashboard_page
    from shared.contracts.c4_trust import C4TrustAssessment

    rows = s.execute(select(table)).all()
    assert len(rows) == 2
    assert len(get_dashboard_page(s, page="c1", source="SIMULATED")["rows"]) == 2
    assert not get_dashboard_page(s, page="c1", source="PHYSICAL_DEMO")["rows"]
    now = datetime.now(UTC)  # observed visibility after actual test commit
    for row in rows:
        document = ap.Document(*row)
        o = hp.prepare_observations(plan.target.packet)
        observation = next(r.observation for r in o if r.observation.observation_id == row.oid)
        gate = C4TrustAssessment(
            schema_version="1.0",
            assessment_id=plan.target.c4_assessment_id,
            packet_id=observation.packet_id,
            device_id=observation.device_id,
            trust_label="TRUSTED",
            mandatory_security_pass=True,
            routing_outcome="ACCEPT",
            generated_at=plan.target.accepted_at,
            correlation_id=observation.correlation_id,
            test_run_id=observation.test_run_id,
        )
        eligibility = de.review_direct(
            document,
            observation,
            gate,
            origin=SourceOrigin.SIMULATED,
            test_run_id="demo",
            provenance=RecoveryProvenance.DIRECT,
            c1_visible_at=now,
            as_of=now,
        )
        assert eligibility.diagnostic_context
        body = json.loads(document.body)
        assert len(body["assessment"]["class_probabilities"]) == 3
        assert body["model"]["model_sha256"] == ap.ModelIdentity().model_sha256
        print(
            "Actual pinned-model assessment:",
            row.oid,
            body["assessment"]["credibility_label"],
            body["assessment"]["class_probabilities"],
            eligibility.reason,
        )
    return {r.aid for r in rows}


@pytest.mark.skipif(os.getenv("C1_RUN_COMPOSITION_SQLITE") != "1", reason="Opt-in native SQLite")
def test_real_model_sqlite_callback(tmp_path):
    from sqlalchemy import create_engine, event, select
    from sqlalchemy.orm import Session, attributes, sessionmaker

    from apps.ingestion.persistence import persist_telemetry_packet
    from database.evidence_models import ComponentEvidenceRecord
    from database.models import SensorObservationRecord, TelemetryPacketRecord

    plan = plan_with_manifest()
    table = table_fixture()
    engine = create_engine("sqlite:///" + str(tmp_path / "c1.db"))
    engine.dialect.type_compiler_instance.visit_JSONB = lambda *a, **kw: "JSON"

    class LocalSession(Session):
        pass

    @event.listens_for(LocalSession, "loaded_as_persistent")
    def restore_utc(session, obj):
        if isinstance(obj, (TelemetryPacketRecord, SensorObservationRecord)):
            for key in ("observed_at", "received_at"):
                attributes.set_committed_value(obj, key, getattr(obj, key).replace(tzinfo=UTC))

    factory = sessionmaker(
        bind=engine, class_=LocalSession, expire_on_commit=False, autoflush=False
    )
    try:
        with engine.begin() as conn:
            for t in models(table):
                t.create(conn)
        with factory() as s, s.begin():
            persist_telemetry_packet(s, plan.target.packet)
        callback = None

        class QueueDouble:
            # Only the queue/receipt is a test double. Session, model, storage and
            # Core evidence publication are actual. No C4 SQL on SQLite.
            delivered = False

            def process_next(self):
                if self.delivered:
                    return None
                with factory() as s, s.begin():
                    ref = callback(s, F["item"](plan))
                self.delivered = True
                return SimpleNamespace(
                    packet_id=plan.target.packet.packet_id,
                    observation_id=plan.target.accepted_id,
                    processing_reference=ref,
                )

        def capture(session_factory, processor):
            nonlocal callback
            assert session_factory is factory
            callback = processor
            return QueueDouble()

        with patch.object(ri, "make_worker", capture):
            runtime = compose(factory, plan, table)
        publish = hp._publish

        def fail(s, results):
            publish(s, results)
            raise RuntimeError("after evidence flush")

        with (
            patch.object(hp, "_publish", fail),
            pytest.raises(RuntimeError, match="after evidence"),
        ):
            runtime.poll_once()
        with factory() as s:
            assert not s.execute(select(table)).all()
            assert not s.execute(select(ComponentEvidenceRecord)).scalars().all()
            assert ap.original_packet(s, plan.target.packet.packet_id) == plan.target.packet
        result = runtime.poll_once()
        assert result.status == "DELIVERED"
        assert result.receipt.processing_reference == ap.processing_reference(
            plan.target.accepted_id
        )
        assert runtime.poll_once().status == "IDLE"
        with factory() as s, s.begin():
            inspect_results(s, table, plan)
        with (
            factory() as s,
            s.begin(),
            pytest.raises(ri.DeliveryBlocked, match="CONFLICT|ALREADY_STAGED"),
        ):
            callback(s, F["item"](plan))
        print("SQLite: raw preserved; C1 transaction rolled back; retry committed; queue double")
    finally:
        engine.dispose()


@pytest.mark.skipif(os.getenv("C1_RUN_COMPOSITION_PG") != "1", reason="Opt-in disposable PG")
def test_actual_c4_worker_postgres(tmp_path):
    from components.c4_trust.postgres_accepted import (
        PostgresAcceptedTelemetrySink,
        PostgresAcceptedTelemetryStore,
    )
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool
    from sqlalchemy.schema import CreateTable

    from apps.ingestion.persistence import persist_telemetry_packet
    from shared.contracts.c4_trust import C4TrustAssessment

    plan = plan_with_manifest()
    packet = plan.target.packet
    gate = C4TrustAssessment(
        schema_version="1.0",
        assessment_id="fixture-c4",
        packet_id=packet.packet_id,
        device_id=packet.device_id,
        trust_label="TRUSTED",
        mandatory_security_pass=True,
        routing_outcome="ACCEPT",
        generated_at=datetime.now(UTC),
        correlation_id=packet.correlation_id,
        test_run_id=packet.test_run_id,
    )
    server = None
    engine = None
    try:
        url = os.getenv("C1_DISPOSABLE_PG_URL")
        if url:
            # Never use the project's normal DATABASE_URL, even if present.
            assert os.getenv("C1_CONFIRM_DISPOSABLE_PG") == "YES"
            assert url.startswith("postgresql+psycopg://")
        else:
            import pgserver

            server = pgserver.get_server(tmp_path / "postgres", cleanup_mode="delete")
            url = server.get_uri().replace("postgresql://", "postgresql+psycopg://")
        engine = create_engine(url, poolclass=NullPool)
        with engine.connect() as conn:
            table = table_fixture()
            with conn.begin():
                print("PostgreSQL", conn.scalar(text("SHOW server_version")))
                for t in models(table):
                    ddl = str(CreateTable(t).compile(dialect=engine.dialect))
                    conn.exec_driver_sql(ddl.replace("CREATE TABLE", "CREATE TEMP TABLE", 1))
                conn.execute(
                    text("""CREATE TEMP TABLE c4_accepted_telemetry(
                    observation_id text primary key, packet_id text unique not null,
                    device_id text, zone_id text, received_at timestamptz, telemetry_data jsonb,
                    c4_assessment_id text, c4_outcome text check(c4_outcome='ACCEPT'),
                    source_origin text, created_at timestamptz)""")
                )
                conn.execute(
                    text("""CREATE TEMP TABLE c4_c1_delivery_receipts(
                    observation_id text primary key references c4_accepted_telemetry,
                    c4_assessment_id text, processing_reference text not null,
                    acknowledged_at timestamptz default now())""")
                )
                conn.execute(
                    text("""CREATE TEMP TABLE c4_c1_delivery_deferrals (
                    observation_id text primary key references c4_accepted_telemetry,
                    attempts integer not null, deferred_until timestamptz, last_error text,
                    status text not null, created_at timestamptz not null,
                    updated_at timestamptz not null)""")
                )

            def factory():
                return Session(bind=conn, autoflush=False, expire_on_commit=False)

            with factory() as s, s.begin():
                persist_telemetry_packet(s, packet)
                PostgresAcceptedTelemetrySink().accept(packet, gate, s)
            with factory() as s, s.begin():
                record = PostgresAcceptedTelemetryStore(s).get_by_packet_id(packet.packet_id)
            visible = datetime.now(UTC)
            plan = replace(
                plan,
                target=replace(
                    plan.target,
                    accepted_id=record.observation_id,
                    c4_assessment_id=gate.assessment_id,
                    accepted_at=visible,
                    available_at=visible,
                ),
                as_of=visible,
            )

            def counts():
                with factory() as s:
                    return [
                        s.scalar(text("SELECT count(*) FROM " + name))
                        for name in (
                            "telemetry_packets",
                            "sensor_observations",
                            "fixture_c1_decisions",
                            "component_evidence_events",
                            "c4_c1_delivery_receipts",
                        )
                    ]

            runtime = compose(factory, plan, table)
            publish = hp._publish

            def fail(s, results):
                publish(s, results)
                raise RuntimeError("after evidence flush")

            clock = [datetime.now(UTC)]
            with patch.object(runtime.worker, "_clock", lambda: clock[0]):
                with patch.object(hp, "_publish", fail):
                    assert runtime.poll_once().status == "IDLE"
                assert counts() == [1, 2, 0, 0, 0]
                rows = runtime.worker.list_deferrals()
                assert len(rows) == 1 and rows[0].attempts == 1
                assert rows[0].status == "DEFERRED"
                assert "after evidence" in rows[0].last_error
                assert rows[0].observation_id == record.observation_id
                assert runtime.poll_once().status == "IDLE"
                assert runtime.worker.list_deferrals() == rows
                clock[0] = rows[0].deferred_until
                receipt = runtime.poll_once()
            assert receipt.status == "DELIVERED"
            assert receipt.receipt.processing_reference == ap.processing_reference(
                record.observation_id
            )
            assert counts() == [1, 2, 2, 2, 1]
            assert runtime.poll_once().status == "IDLE"
            with factory() as s, s.begin():
                inspect_results(s, table, plan)
            print("Actual C4 worker: rollback [1,2,0,0,0]; committed [1,2,2,2,1]")
            # Explicit test-only opt-in; production remains disabled pending Core approval.
            rain = packet.model_copy(
                update={
                    "packet_id": packet.packet_id + "-rain",
                    "sequence_no": None if packet.sequence_no is None else packet.sequence_no + 1,
                    "measurements": [
                        packet.measurements[0].model_copy(
                            update={
                                "sensor_type": "RAINFALL",
                                "unit": "mm",
                                "value": 1.2,
                            }
                        )
                    ],
                }
            )
            assert rain.sequence_no == (
                None if packet.sequence_no is None else packet.sequence_no + 1
            )
            rain_gate = gate.model_copy(
                update={
                    "packet_id": rain.packet_id,
                    "assessment_id": "fixture-c4-rain",
                }
            )
            with factory() as s, s.begin():
                persist_telemetry_packet(s, rain)
                PostgresAcceptedTelemetrySink().accept(rain, rain_gate, s)
            context_runtime = ri.compose_runtime(
                session_factory=factory,
                plan_source=cp.InMemoryPlanSource((plan,)),
                pin_lookup=lambda s, key: None,
                store=ap.SQLStore(*table.c),
                model_directory=Path(os.environ["C1_XGB_ARTIFACT_DIR"]),
                origin=SourceOrigin.SIMULATED,
                test_run_id="demo",
                allow_rain_context_receipt=True,
            )
            before = counts()
            result = context_runtime.poll_once()
            assert result.status == "CONTEXT_ONLY"
            assert result.packet_id == rain.packet_id
            assert result.receipt.c4_assessment_id == rain_gate.assessment_id
            assert result.receipt.processing_reference.startswith("c1-context-rain-v1:")
            assert counts() == before[:4] + [before[4] + 1]
            assert not any(
                d.observation_id == result.accepted_id
                for d in context_runtime.worker.list_deferrals()
            )
            assert context_runtime.poll_once().status == "IDLE"
            with factory() as s, s.begin():
                assert ap.original_packet(s, rain.packet_id) == rain

    finally:
        if engine is not None:
            engine.dispose()
        if server is not None:
            server.cleanup()


@pytest.mark.skipif(
    os.getenv("C1_RUN_DOWNSTREAM_CONTRACTS") != "1", reason="Requires reviewed C3 branch"
)
def test_reviewed_c3_consumer():
    from components.c3_forecasting.golden_reader import GoldenRecord

    from shared.contracts.golden_timeline import GoldenObservation
    from shared.enums import C1CredibilityLabel

    for label in C1CredibilityLabel:
        d, o, gate, kwargs = U["candidate"](F["scenario"](), label)
        review = de.review_direct(d, o, gate, **kwargs)
        # A Golden fixture explicitly assembled by this TEST, not a C1 publisher.
        g = GoldenObservation(
            schema_version="1.0",
            golden_observation_id="fixture-golden",
            source_observation_id=o.observation_id,
            zone_id=o.zone_id,
            device_id=o.device_id,
            sensor_instance_id=o.sensor_instance_id,
            observed_at=o.observed_at,
            available_at=kwargs["c1_visible_at"],
            value=o.value,
            unit=o.unit,
            recovery_provenance="DIRECT",
            trust_label=gate.trust_label,
            credibility_label=label,
            is_estimated=False,
            c4_assessment_id=gate.assessment_id,
            c1_assessment_id=d.assessment_id,
            correlation_id=o.correlation_id,
            test_run_id=o.test_run_id,
        )
        record = GoldenRecord("fixture", o.source_origin, kwargs["c1_visible_at"], g)
        assert record.is_eligible is review.golden_candidate
        assert record.is_available_as_of(kwargs["as_of"])
        assert not replace(
            record, stored_at=kwargs["as_of"].replace(year=kwargs["as_of"].year + 1)
        ).is_available_as_of(kwargs["as_of"])
        print("Reviewed C3 reader", label, record.is_eligible)


@pytest.mark.skipif(
    os.getenv("C1_RUN_DOWNSTREAM_CONTRACTS") != "1", reason="Requires C2/C3/C4 checkout"
)
def test_reviewed_worker_and_c2_policy():
    from components.c2_diagnostics.diagnosis import diagnose_silence
    from components.c2_diagnostics.recovery_policy import RecoveryResources, select_recovery_action
    from components.c4_trust.c1_handoff import PostgresC1HandoffWorker

    from shared.contracts.c2_diagnostics import SilenceEvent
    from shared.enums import C2Action

    plan = plan_with_manifest()

    def no_connection():
        raise AssertionError("Runtime composition must not open a database")

    runtime = compose(no_connection, plan, table_fixture())
    assert isinstance(runtime.worker, PostgresC1HandoffWorker)
    # No real C2 direct assessment consumer in reviewed branch; show that C1
    # diagnostic evidence does not authorize recovery/fusion by itself.
    t = plan.as_of
    silence = SilenceEvent(
        schema_version="1.0",
        silence_event_id="fixture-silence",
        zone_id=plan.target.packet.zone_id,
        device_id=plan.target.packet.device_id,
        detected_at=t,
        expected_at=t,
        deadline_at=t,
        operating_mode="RISK",
        policy_version="fixture",
        state="CONFIRMED_SILENCE",
        test_run_id="demo",
    )
    diagnosis = diagnose_silence(
        silence,
        generated_at=t,
        communication_path_fault_observed=True,
    )
    assert select_recovery_action(diagnosis, resources=RecoveryResources()) == C2Action.ESCALATE
