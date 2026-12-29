"""Opt-in disposable SQLAlchemy databases. No user database configuration."""

import json
import os
import runpy
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from components.c1_credibility import assessment_persistence as ap
from components.c1_credibility import context_provider as cp
from components.c1_credibility import handoff_processor as hp
from shared.enums import SourceOrigin

F = runpy.run_path(str(Path(__file__).parents[1] / "unit" / "test_c1_assessment_persistence.py"))


def fixture_table():
    from sqlalchemy import Column, MetaData, String, Table, Text

    return Table(
        "fixture_decisions",
        MetaData(),
        Column("oid", String, primary_key=True),
        Column("aid", String, unique=True, nullable=False),
        Column("ref", String, nullable=False),
        Column("body", Text, nullable=False),
    )


@pytest.mark.skipif(os.getenv("C1_RUN_RESULT_SQLITE") != "1", reason="Opt-in isolated SQLAlchemy")
def test_sqlite_store(tmp_path):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    table = fixture_table()
    engine = create_engine("sqlite:///" + str(tmp_path / "check.db"))
    try:
        table.create(engine)
        store = ap.SQLStore(*table.c)
        plan = ap.identify(F["scenario"]())
        batch = F["batch_for"](plan)
        with Session(engine) as s:
            with pytest.raises(hp.BlockedPacket):
                ap.stage(s, plan, batch, store)
            with pytest.raises(RuntimeError, match="fixture"), s.begin():
                ref = ap.stage(s, plan, batch, store)
                raise RuntimeError("fixture")
        with Session(engine) as s, s.begin():
            assert s.execute(select(table)).all() == []
            assert ap.stage(s, plan, batch, store) == ref
        with Session(engine) as s, s.begin():
            assert ap.stage(s, plan, batch, store) == ref
            assert len(s.execute(select(table)).all()) == 2
            changed = replace(plan, snapshot=replace(plan.snapshot, reference="changed"))
            with pytest.raises(hp.BlockedPacket, match="CONFLICT"):
                ap.stage(s, changed, batch, store)
    finally:
        engine.dispose()


@pytest.mark.skipif(
    os.getenv("C1_RUN_RESULT_PG") != "1", reason="Opt-in disposable PG + C4 + model"
)
def test_postgres_worker(tmp_path):
    from importlib import import_module

    import pgserver
    from sqlalchemy import create_engine, select, text
    from sqlalchemy.orm import Session
    from sqlalchemy.schema import CreateTable

    from apps.observability.read import get_dashboard_page
    from database.evidence_models import ComponentEvidenceRecord
    from database.models import SensorObservationRecord, TelemetryPacketRecord
    from shared.contracts.c4_trust import C4TrustAssessment

    accepted = import_module("components.c4_trust.postgres_accepted")
    root = Path(os.environ["C1_XGB_ARTIFACT_DIR"])
    plan = F["scenario"]()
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
    )
    server = pgserver.get_server(tmp_path / "data", cleanup_mode="delete")
    engine = None
    try:
        engine = create_engine(server.get_uri().replace("postgresql://", "postgresql+psycopg://"))
        with engine.connect() as conn:
            table = fixture_table()
            store = ap.SQLStore(*table.c)
            with conn.begin():
                print("Disposable PostgreSQL", conn.scalar(text("SHOW server_version")))
                for t in (
                    TelemetryPacketRecord.__table__,
                    SensorObservationRecord.__table__,
                    ComponentEvidenceRecord.__table__,
                    table,
                ):
                    ddl = str(CreateTable(t).compile(dialect=engine.dialect))
                    conn.exec_driver_sql(ddl.replace("CREATE TABLE", "CREATE TEMP TABLE", 1))
                conn.execute(
                    text("""CREATE TEMP TABLE c4_accepted_telemetry(
                    observation_id text primary key,packet_id text unique not null,
                    device_id text,zone_id text,received_at timestamptz,telemetry_data jsonb,
                    c4_assessment_id text,c4_outcome text check(c4_outcome='ACCEPT'),
                    source_origin text,created_at timestamptz)""")
                )
                conn.execute(
                    text("""CREATE TEMP TABLE c4_c1_delivery_receipts(
                    observation_id text primary key references c4_accepted_telemetry,
                    c4_assessment_id text,processing_reference text not null,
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
                return Session(bind=conn)

            def counts():
                with factory() as s:
                    return [
                        s.scalar(text("SELECT count(*) FROM " + t))
                        for t in (
                            "telemetry_packets",
                            "sensor_observations",
                            "fixture_decisions",
                            "component_evidence_events",
                            "c4_c1_delivery_receipts",
                        )
                    ]

            with factory() as s, s.begin():
                assert accepted.PostgresAcceptedTelemetrySink().accept(packet, gate, s)
            with factory() as s, s.begin():
                record = accepted.PostgresAcceptedTelemetryStore(s).get_by_packet_id(
                    packet.packet_id
                )
                with pytest.raises(hp.BlockedPacket, match="ORIGINAL_PACKET"):
                    ap.original_packet(s, packet.packet_id)
            # Post-commit observation of visibility, explicitly a test-only conservative bound.
            now = datetime.now(UTC)
            target = replace(
                plan.target,
                accepted_id=record.observation_id,
                c4_assessment_id=record.c4_assessment_id,
                accepted_at=now,
                available_at=now,
            )
            plan = replace(
                plan,
                target=target,
                as_of=now,
                manifest_json=(root / "c1_xgboost_v2_realistic_manifest.json").read_text(),
            )
            proc = ap.PersistentProcessor(
                hp.AssessmentService(root),
                cp.InMemoryPlanSource((plan,)),
                store,
                SourceOrigin.SIMULATED,
            )
            worker = hp.make_worker(factory, proc)
            publish = hp._publish
            seen = []

            def fail(s, results):
                publish(s, results)
                seen.extend(r.assessment.assessment_id for r in results)
                assert len(s.execute(select(table)).all()) == 2
                assert s.scalar(text("SELECT count(*) FROM component_evidence_events")) == 2
                raise RuntimeError("post-flush failure")

            clock = [datetime.now(UTC)]
            with patch.object(worker, "_clock", lambda: clock[0]):
                with patch.object(hp, "_publish", fail):
                    assert worker.process_next() is None
                assert counts() == [0, 0, 0, 0, 0]
                rows = worker.list_deferrals()
                assert len(rows) == 1 and rows[0].attempts == 1
                assert rows[0].status == "DEFERRED"
                assert "post-flush failure" in rows[0].last_error
                assert worker.process_next() is None
                assert worker.list_deferrals() == rows
                clock[0] = rows[0].deferred_until
                receipt = worker.process_next()
                assert receipt.observation_id == rows[0].observation_id
            assert receipt.processing_reference == ap.processing_reference(record.observation_id)
            assert hp.make_worker(factory, proc).process_next() is None
            assert counts() == [1, 2, 2, 2, 1]
            with factory() as s, s.begin():
                assert ap.original_packet(s, packet.packet_id) == packet
                assert len(get_dashboard_page(s, page="c1", source="SIMULATED")["rows"]) == 2
                assert not get_dashboard_page(s, page="c1", source="PHYSICAL_DEMO")["rows"]
                rows = s.execute(select(table)).all()
                assert {r.aid for r in rows} == set(seen)
                for r in rows:
                    body = json.loads(r.body)
                    assert r.ref == receipt.processing_reference
                    assert body["accepted_id"] == receipt.observation_id
                    assert body["c4_assessment_id"] == gate.assessment_id
                    assert len(body["assessment"]["class_probabilities"]) == 3
                    assert body["assessment"]["observation_id"] == r.oid
                    assert body["trace"]["test_run_id"] == "demo"
                    assert body["assessment"]["correlation_id"] == "trace"
            print("Rollback 0/0/0/0/0, retry and duplicate poll", counts())
    finally:
        if engine is not None:
            engine.dispose()
        server.cleanup()


@pytest.mark.skipif(os.getenv("C1_RUN_RESULT_NATIVE") != "1", reason="Opt-in SQLite + real model")
def test_sqlite_native_callback(tmp_path):
    from sqlalchemy import create_engine, event, select, text
    from sqlalchemy.orm import Session, attributes

    from apps.observability.read import get_dashboard_page
    from database.evidence_models import ComponentEvidenceRecord
    from database.models import SensorObservationRecord, TelemetryPacketRecord

    root = Path(os.environ["C1_XGB_ARTIFACT_DIR"])
    plan = replace(
        F["scenario"](), manifest_json=(root / "c1_xgboost_v2_realistic_manifest.json").read_text()
    )
    table = fixture_table()
    engine = create_engine("sqlite:///" + str(tmp_path / "native.db"))
    engine.dialect.type_compiler_instance.visit_JSONB = lambda *a, **kw: "JSON"

    class LocalSession(Session):
        pass

    @event.listens_for(LocalSession, "loaded_as_persistent")
    def restore_utc(session, obj):
        if isinstance(obj, (TelemetryPacketRecord, SensorObservationRecord)):
            for k in ("received_at", "observed_at"):
                attributes.set_committed_value(obj, k, getattr(obj, k).replace(tzinfo=UTC))

    def counts(s):
        return [
            s.scalar(text("SELECT count(*) FROM " + t))
            for t in (
                "telemetry_packets",
                "sensor_observations",
                "fixture_decisions",
                "component_evidence_events",
            )
        ]

    try:
        with engine.begin() as conn:
            for t in (
                TelemetryPacketRecord.__table__,
                SensorObservationRecord.__table__,
                ComponentEvidenceRecord.__table__,
                table,
            ):
                t.create(conn)
        proc = ap.PersistentProcessor(
            hp.AssessmentService(root),
            cp.InMemoryPlanSource((plan,)),
            ap.SQLStore(*table.c),
            SourceOrigin.SIMULATED,
        )
        with (
            pytest.raises(RuntimeError, match="after staging"),
            LocalSession(engine) as s,
            s.begin(),
        ):
            ref = proc(s, F["item"](plan))
            first = {r.aid for r in s.execute(select(table))}
            assert counts(s) == [1, 2, 2, 2]
            raise RuntimeError("after staging")
        with LocalSession(engine) as s, s.begin():
            assert counts(s) == [0, 0, 0, 0]
            assert proc(s, F["item"](plan)) == ref
        with LocalSession(engine) as s, s.begin():
            assert ap.original_packet(s, plan.target.packet.packet_id) == plan.target.packet
            rows = s.execute(select(table)).all()
            assert {r.aid for r in rows} == first
            assert len(get_dashboard_page(s, page="c1", source="SIMULATED")["rows"]) == 2
            assert get_dashboard_page(s, page="c1", source="PHYSICAL_DEMO")["rows"] == []
            for row in rows:
                doc = json.loads(row.body)
                assert doc["assessment"]["correlation_id"] == "trace"
                assert doc["assessment"]["test_run_id"] == "demo"
                assert doc["trace"]["observation"]["observation_id"] == row.oid
                assert len(doc["assessment"]["class_probabilities"]) == 3
                assert doc["model"]["model_sha256"] == ap.ModelIdentity().model_sha256
            print("Real model + SQLite | rolled back [0,0,0,0] | committed", counts(s))
        with (
            pytest.raises(hp.BlockedPacket, match="CONFLICT|ALREADY_STAGED"),
            LocalSession(engine) as s,
            s.begin(),
        ):
            proc(s, F["item"](plan))
        with LocalSession(engine) as s:
            assert counts(s) == [1, 2, 2, 2]
    finally:
        engine.dispose()
