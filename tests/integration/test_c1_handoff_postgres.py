"""Opt-in tests. Disposable PostgreSQL or SQLite, never project settings or DATABASE_URL.

Real C4 worker, real XGBoost, simulated inputs and test-only full-result storage.
Requires combined C4 and C1 sources. No external DB or device access.
"""

import json
import os
import runpy
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from components.c1_credibility import handoff_processor as hp
from shared.contracts.c4_trust import C4TrustAssessment
from shared.enums import SourceOrigin


@pytest.mark.skipif(os.getenv("C1_RUN_DISPOSABLE_PG") != "1", reason="Opt-in disposable Linux PG")
def test_native_worker_rollback_retry_and_dashboard(tmp_path):
    import pgserver
    from components.c4_trust.postgres_accepted import PostgresAcceptedTelemetrySink
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from sqlalchemy.schema import CreateTable

    from apps.observability.read import get_dashboard_page
    from components.c1_credibility.inference_adapter import verify_artifacts
    from database.evidence_models import ComponentEvidenceRecord
    from database.models import SensorObservationRecord, TelemetryPacketRecord

    root = Path(os.environ["C1_XGB_ARTIFACT_DIR"])
    verify_artifacts(root)
    manifest = json.loads((root / "c1_xgboost_v2_realistic_manifest.json").read_bytes())
    fixtures = runpy.run_path(
        str(Path(__file__).parents[1] / "unit" / "test_c1_handoff_processor.py")
    )
    packet = fixtures["mixed"]()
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

    class TestBindings:
        def resolve(self, session, item):
            available = session.scalar(
                text("SELECT created_at FROM c4_accepted_telemetry WHERE observation_id=:key"),
                {"key": item.observation_id},
            )
            return hp.Delivery(original=packet, available_at=available, as_of=available)

        def context(self, session, delivery, reading):
            return replace(fixtures["context"](reading), manifest=manifest)

        def stage_results(self, session, batch):
            for r in batch.results:
                session.execute(
                    text(
                        "INSERT INTO test_results VALUES (:id,:accepted,:c4,CAST(:body AS jsonb))"
                    ),
                    dict(
                        id=r.assessment.assessment_id,
                        accepted=batch.accepted_id,
                        c4=batch.c4_assessment_id,
                        body=r.assessment.model_dump_json(),
                    ),
                )
            return "fixture:" + batch.accepted_id

    server = pgserver.get_server(tmp_path / "data", cleanup_mode="delete")
    try:
        engine = create_engine(server.get_uri().replace("postgresql://", "postgresql+psycopg://"))
        with engine.connect() as conn:
            with conn.begin():
                for model in (
                    TelemetryPacketRecord,
                    SensorObservationRecord,
                    ComponentEvidenceRecord,
                ):
                    ddl = str(CreateTable(model.__table__).compile(dialect=engine.dialect))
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
                conn.execute(
                    text("""CREATE TEMP TABLE test_results(
                    id text primary key, accepted text,c4 text,body jsonb)""")
                )

            def factory():
                return Session(bind=conn)

            def counts():
                with factory() as s:
                    return [
                        s.scalar(text("SELECT count(*) FROM " + table))
                        for table in (
                            "telemetry_packets",
                            "sensor_observations",
                            "test_results",
                            "component_evidence_events",
                            "c4_c1_delivery_receipts",
                        )
                    ]

            with factory() as s, s.begin():
                assert PostgresAcceptedTelemetrySink().accept(packet, gate, s)
            proc = hp.C1Processor(
                hp.AssessmentService(root), TestBindings(), SourceOrigin.SIMULATED
            )
            worker = hp.make_worker(factory, proc)
            publish = hp._publish

            def fail_after_flush(session, results):
                publish(session, results)
                assert session.scalar(text("SELECT count(*) FROM component_evidence_events")) == 2
                raise RuntimeError("intentional post-flush failure")

            clock = [datetime.now(UTC)]
            with patch.object(worker, "_clock", lambda: clock[0]):
                with patch.object(hp, "_publish", fail_after_flush):
                    assert worker.process_next() is None
                assert counts() == [0, 0, 0, 0, 0]
                rows = worker.list_deferrals()
                assert len(rows) == 1 and rows[0].attempts == 1
                assert rows[0].status == "DEFERRED"
                assert "intentional post-flush failure" in rows[0].last_error
                assert worker.process_next() is None
                assert worker.list_deferrals() == rows
                clock[0] = rows[0].deferred_until
                receipt = worker.process_next()
                assert receipt.observation_id == rows[0].observation_id
            assert receipt.processing_reference == "fixture:" + receipt.observation_id
            assert hp.make_worker(factory, proc).process_next() is None
            assert counts() == [1, 3, 2, 2, 1]
            with factory() as s:
                events = s.query(ComponentEvidenceRecord).all()
                assert {e.observation_id for e in events} == {
                    hp.make_observation_id(packet.packet_id, i) for i in (1, 2)
                }
                assert s.get(TelemetryPacketRecord, packet.packet_id).transport["rssi_dbm"] == -70
                page = get_dashboard_page(s, page="c1", source="SIMULATED")
                assert page["status"] == "STORED_RECORDS"
                assert len(page["rows"]) == 2
                assert get_dashboard_page(s, page="c1", source="PHYSICAL_DEMO")["rows"] == []
                assert (
                    s.scalar(text("SELECT count(*) FROM test_results WHERE c4='fixture-c4'")) == 2
                )
        engine.dispose()
    finally:
        server.cleanup()


@pytest.mark.skipif(
    os.getenv("C1_RUN_HANDOFF_CONTRACT") != "1", reason="Opt-in combined C1/C3/C4 checkout"
)
def test_native_handoff_contract_without_database():
    """Actual worker and model, session double, simulated C4 and Golden inputs only."""
    from dataclasses import asdict
    from unittest.mock import MagicMock

    from components.c3_forecasting.golden_reader import GoldenRowParser
    from components.c4_trust.accepted_telemetry import record_from_assessment

    from apps.observability.publish import from_golden
    from apps.observability.read import _series
    from database.evidence_models import ComponentEvidenceRecord
    from database.models import SensorObservationRecord, TelemetryPacketRecord
    from shared.contracts.golden_timeline import GoldenObservation

    root = Path(os.environ["C1_XGB_ARTIFACT_DIR"])
    fixture = runpy.run_path(
        str(Path(__file__).parents[1] / "unit" / "test_c1_handoff_processor.py")
    )
    packet = fixture["mixed"]()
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
    record = record_from_assessment(packet, gate)
    session = MagicMock()
    session.__enter__.return_value = session
    session.in_transaction.return_value = True
    candidate, existing, accepted, receipt = [MagicMock() for _ in range(4)]
    candidate.mappings().one_or_none.return_value = asdict(record)
    existing.mappings().one.return_value = {"receipted": False, "deferred": False}
    accepted.mappings().one_or_none.return_value = asdict(record)
    receipt.scalar_one.return_value = datetime.now(UTC)
    session.execute.side_effect = [candidate, existing, accepted, receipt]
    staged = []
    session.add.side_effect = staged.append
    session.get.side_effect = lambda model, key: next(
        (row for row in staged if isinstance(row, model) and row.observation_id == key), None
    )
    bindings = MagicMock()
    bindings.resolve.return_value = hp.Delivery(
        original=packet, available_at=record.created_at, as_of=record.created_at
    )
    bindings.context.side_effect = lambda s, d, r: fixture["context"](r)
    bindings.stage_results.return_value = "fixture-only"
    proc = hp.C1Processor(hp.AssessmentService(root), bindings, SourceOrigin.SIMULATED)
    assert (
        hp.make_worker(lambda: session, proc).process_next().processing_reference == "fixture-only"
    )
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    assert isinstance(staged[0], TelemetryPacketRecord)
    assert staged[0].transport["rssi_dbm"] == -70
    raw = [o for o in staged if isinstance(o, SensorObservationRecord)]
    events = [e for e in staged if isinstance(e, ComponentEvidenceRecord)]
    assert (len(raw), len(events)) == (3, 2)
    series = _series(raw, events)
    assert len(series["raw"]) == 3
    assert len(series["c1_clean"]) == sum(e.payload["credibility_label"] == "CLEAN" for e in events)
    batch = bindings.stage_results.call_args.args[1]
    assert len(batch.results) == 2
    for result in batch.results:
        # Contract projection only. C1 must never write Golden records.
        obs = result.trace.observation
        a = result.assessment
        g = GoldenObservation(
            schema_version="1.0",
            golden_observation_id="fixture-" + obs.observation_id,
            source_observation_id=obs.observation_id,
            zone_id=obs.zone_id,
            device_id=obs.device_id,
            sensor_instance_id=obs.sensor_instance_id,
            observed_at=obs.observed_at,
            available_at=a.generated_at,
            value=obs.value,
            unit=obs.unit,
            recovery_provenance="DIRECT",
            trust_label=gate.trust_label,
            credibility_label=a.credibility_label,
            is_estimated=False,
            c4_assessment_id=batch.c4_assessment_id,
            c1_assessment_id=a.assessment_id,
            test_run_id=obs.test_run_id,
            correlation_id=obs.correlation_id,
        )
        row = from_golden(g, packet.source_origin).model_dump()
        row["stored_at"] = datetime.now(UTC)
        parsed = GoldenRowParser().parse(row)
        assert parsed.observation.c1_assessment_id == a.assessment_id
        assert parsed.is_eligible == (a.credibility_label.value in {"CLEAN", "VALID_EVENT"})


@pytest.mark.skipif(
    os.getenv("C1_RUN_HANDOFF_SQLITE") != "1", reason="Opt-in SQLite with real model"
)
def test_disposable_sqlite_atomic_staging():
    """Actual Core writes and caller rollback. No C4 queue, locks or receipt."""
    from types import SimpleNamespace

    from sqlalchemy import create_engine, event, text
    from sqlalchemy.orm import Session, attributes

    from apps.observability.read import get_dashboard_page
    from database.evidence_models import ComponentEvidenceRecord
    from database.models import SensorObservationRecord, TelemetryPacketRecord

    fixture = runpy.run_path(
        str(Path(__file__).parents[1] / "unit" / "test_c1_handoff_processor.py")
    )
    packet = fixture["mixed"]()
    item = SimpleNamespace(packet=packet, observation_id="test-only", c4_assessment_id="fixture-c4")
    engine = create_engine("sqlite+pysqlite:///:memory:")
    # Local dialect only. SQLite loses timezone info and has no native JSONB.
    engine.dialect.type_compiler_instance.visit_JSONB = lambda *args, **kwargs: "JSON"
    models = (TelemetryPacketRecord, SensorObservationRecord, ComponentEvidenceRecord)
    with engine.begin() as connection:
        for model in models:
            model.__table__.create(connection)
        connection.execute(text("CREATE TABLE fixture_results (id text primary key, body text)"))

    class LocalSession(Session):
        pass

    @event.listens_for(LocalSession, "loaded_as_persistent")
    def restore_utc(session, obj):
        if isinstance(obj, (TelemetryPacketRecord, SensorObservationRecord)):
            for key in ("received_at", "observed_at"):
                attributes.set_committed_value(obj, key, getattr(obj, key).replace(tzinfo=UTC))

    class LocalBindings:
        def resolve(self, s, item):
            return hp.Delivery(
                original=packet, available_at=packet.received_at, as_of=packet.received_at
            )

        def context(self, s, d, r):
            return fixture["context"](r)

        def stage_results(self, s, batch):
            for r in batch.results:
                s.execute(
                    text("INSERT INTO fixture_results VALUES (:id,:body)"),
                    dict(id=r.assessment.assessment_id, body=r.assessment.model_dump_json()),
                )
            return "fixture-only"

    processor = hp.C1Processor(
        hp.AssessmentService(Path(os.environ["C1_XGB_ARTIFACT_DIR"])),
        LocalBindings(),
        SourceOrigin.SIMULATED,
    )

    def counts(s):
        return [s.query(model).count() for model in models] + [
            s.scalar(text("SELECT COUNT(*) FROM fixture_results"))
        ]

    with pytest.raises(RuntimeError, match="caller failure"), LocalSession(engine) as s, s.begin():
        assert processor(s, item) == "fixture-only"
        assert counts(s) == [1, 3, 2, 2]
        raise RuntimeError("caller failure")
    with LocalSession(engine) as s, s.begin():
        assert counts(s) == [0, 0, 0, 0]
        assert processor(s, item) == "fixture-only"
    with LocalSession(engine) as s:
        assert counts(s) == [1, 3, 2, 2]
        assert len(get_dashboard_page(s, page="c1", source="SIMULATED")["rows"]) == 2
        assert get_dashboard_page(s, page="c1", source="PHYSICAL_DEMO")["rows"] == []
    engine.dispose()
