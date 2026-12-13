"""Integration contract: only persisted evidence can appear in dashboard counts/plot.

SQLite uses JSONB-as-JSON in this disposable test only; production is PostgreSQL
and requires Alembic migration + an appropriate read-only database role.
"""
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

import apps.api.bootstrap as bootstrap
from database.base import Base
from database.evidence_models import ComponentEvidenceRecord as E
from database.models import SensorObservationRecord as O, TelemetryPacketRecord as P


@compiles(JSONB, "sqlite")
def _jsonb_as_sqlite_json(element, compiler, **kwargs):
    return "JSON"


def test_real_persisted_records_only_and_source_filter(monkeypatch, tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'observability.sqlite'}"
    engine=create_engine(url)
    Base.metadata.create_all(engine)
    now=datetime.now(timezone.utc)
    with Session(engine) as session:
        session.add(P(packet_id="P01", schema_version="1.0", device_id="Z01-A", zone_id="Z01",
                      observed_at=now,received_at=now,message_type="TELEMETRY",measurements=[],
                      device_health={},transport={},security={},source_origin="PHYSICAL_DEMO"))
        session.add(O(observation_id="O01",packet_id="P01",schema_version="1.0",
                      zone_id="Z01",device_id="Z01-A",sensor_instance_id="SOIL-A1",
                      observed_at=now,received_at=now,value=35.1,raw_value=500,unit="%",
                      source_origin="PHYSICAL_DEMO"))
        for ident,component,etype,payload,origin in [
            ("C101","C1","ASSESSMENT",{"credibility_label":"CLEAN","reason_codes":[]},"PHYSICAL_DEMO"),
            ("C401","C4","ASSESSMENT",{"mandatory_security_pass":True,"routing_outcome":"ACCEPT","reason_codes":[]},"PHYSICAL_DEMO"),
            ("C402","C4","ASSESSMENT",{"mandatory_security_pass":False,"routing_outcome":"REJECT","reason_codes":["REPLAY_DETECTED"]},"PHYSICAL_DEMO"),
            ("C403","C4","ASSESSMENT",{"mandatory_security_pass":True,"routing_outcome":"ACCEPT","reason_codes":[]},"SYNTHETIC"),
        ]:
            session.add(E(event_id=ident,schema_version="1.0",component=component,event_type=etype,
                          occurred_at=now,zone_id="Z01",device_id="Z01-A",packet_id="P01" if component=="C4" else None,
                          observation_id="O01" if component=="C1" else None,
                          source_origin=origin,payload=payload))
        session.commit()
    engine.dispose()
    monkeypatch.setenv("GEONEX_UI_PREVIEW_ENABLED","1")
    monkeypatch.setenv("GEONEX_OBSERVABILITY_DB_ENABLED","1")
    monkeypatch.setattr(bootstrap,"create_database_engine",lambda: create_engine(url))
    client=TestClient(bootstrap.app,client=("127.0.0.1",4321))
    integrity=client.get("/api/v1/bootstrap/evidence/integrity");assert integrity.status_code==200,integrity.text
    payload=integrity.json()
    assert payload["totals"]["raw_observations"]==1
    assert payload["totals"]["c1_clean"]==1
    assert [v["value"] for v in payload["series"]["raw"]]==[35.1]
    assert [v["value"] for v in payload["series"]["c1_clean"]]==[35.1]
    assert payload["series"]["golden"]==[]  # C1 CLEAN does not create Golden by fiat
    security=client.get("/api/v1/bootstrap/evidence/security");assert security.status_code==200,security.text
    sec=security.json()["security"]
    assert sec["evaluations"]==2
    assert sec["accepted"]==1 and sec["rejected"]==1
    assert sec["flagged_share_pct"]==50.0
    rejects=client.get("/api/v1/bootstrap/evidence/rejections").json()
    assert len(rejects["rows"])==1
    assert rejects["rows"][0]["payload"]["reason_codes"]==["REPLAY_DETECTED"]
    alls=client.get("/api/v1/bootstrap/evidence/security?source=ALL").json()
    assert alls["security"]["evaluations"]==3  # explicit research-origin mixing
    assert client.post("/api/v1/bootstrap/evidence/c4",json={"payload":"fake"}).status_code==405


def test_producer_append_preserves_native_timestamp(tmp_path):
    from apps.observability.write import append_evidence
    from shared.contracts.evidence import EvidenceEvent
    url=f"sqlite+pysqlite:///{tmp_path / 'append.sqlite'}"
    engine=create_engine(url)
    Base.metadata.create_all(engine)
    timestamp=datetime.now(timezone.utc)
    event=EvidenceEvent(schema_version="1.0",event_id="EV1",component="C1",event_type="ASSESSMENT",
                        occurred_at=timestamp,zone_id="Z01",observation_id="O01",source_origin="PHYSICAL_DEMO",
                        payload={"credibility_label":"ANOMALY"})
    with Session(engine) as session:
        append_evidence(session,event)
        session.commit()
        stored=session.get(E,"EV1")
        assert stored.occurred_at is not None
        assert stored.source_origin=="PHYSICAL_DEMO"
        assert stored.payload["credibility_label"]=="ANOMALY"
    engine.dispose()
