"""Frozen C1/C2/C4/Golden read-model validation and local-preview safety."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from apps.api.bootstrap import app
from apps.observability.read import _correlate, _series
from shared.contracts.evidence import EvidenceEvent

NOW = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)
BASE = dict(schema_version="1.0", event_id="evt01", occurred_at=NOW,
            zone_id="Z01", device_id="Z01-A", source_origin="PHYSICAL_DEMO")


def event(**values):
    return EvidenceEvent(**(BASE | values))


def test_c1_labels_and_observation_link():
    ok = event(component="C1", event_type="ASSESSMENT", observation_id="O1",
               payload={"credibility_label": "VALID_EVENT"})
    assert ok.payload["credibility_label"] == "VALID_EVENT"
    with pytest.raises(ValidationError):
        event(component="C1", event_type="ASSESSMENT", payload={"credibility_label": "CLEAN"})
    with pytest.raises(ValidationError):
        event(component="C1", event_type="ASSESSMENT", observation_id="O1",
              payload={"credibility_label": "MALICIOUS"})


def test_c4_mandatory_hard_reject_and_packet_link():
    ok = event(component="C4", event_type="ASSESSMENT", packet_id="P1",
               payload={"mandatory_security_pass": False, "routing_outcome": "REJECT"})
    assert ok.payload["routing_outcome"] == "REJECT"
    with pytest.raises(ValidationError):
        event(component="C4", event_type="ASSESSMENT", packet_id="P1",
              payload={"mandatory_security_pass": False, "routing_outcome": "ACCEPT"})
    with pytest.raises(ValidationError):
        event(component="C4", event_type="ASSESSMENT",
              payload={"mandatory_security_pass": True, "routing_outcome": "ACCEPT"})


def test_golden_requires_value_and_provenance():
    ok = event(component="GOLDEN", event_type="OBSERVATION", observation_id="O1",
               payload={"value": 23.5, "recovery_provenance": "BACKUP"})
    assert ok.payload["value"] == 23.5
    with pytest.raises(ValidationError):
        event(component="GOLDEN", event_type="OBSERVATION", observation_id="O1",
              payload={"value": None, "recovery_provenance": "DIRECT"})


def test_c1_c2_30_min_correlations_do_not_mix_zones():
    c1 = SimpleNamespace(component="C1",event_type="ASSESSMENT",event_id="C1-1",
                         occurred_at=NOW-timedelta(minutes=12),zone_id="Z01",
                         payload={"credibility_label":"ANOMALY"}, device_id="A",packet_id="P1",
                         observation_id="O1",correlation_id=None,source_origin="PHYSICAL_DEMO")
    other = SimpleNamespace(**(vars(c1) | {"zone_id":"Z02","event_id":"C1-2"}))
    silence = SimpleNamespace(component="C2", event_type="SILENCE_DETECTED", event_id="C2-1",
                              occurred_at=NOW, zone_id="Z01",device_id="A",payload={})
    backup = SimpleNamespace(component="C2", event_type="BACKUP_RESPONSE",event_id="C2-B",
                             occurred_at=NOW+timedelta(minutes=3),zone_id="Z01",
                             device_id="BK",payload={},packet_id="BP",observation_id="BO",
                             correlation_id=None,source_origin="PHYSICAL_DEMO")
    correlated=_correlate([c1,other,silence,backup])
    assert len(correlated) == 1
    assert [x["event_id"] for x in correlated[0]["c1_context_before"]] == ["C1-1"]
    assert [x["event_id"] for x in correlated[0]["backup_activity_after"]] == ["C2-B"]


def test_clean_series_is_only_labeled_clean_not_silently_approved():
    obs=SimpleNamespace(observed_at=NOW,value=19.0,sensor_instance_id="S1",unit="pct",
                        observation_id="O1",source_origin="PHYSICAL_DEMO",zone_id="Z01")
    c1=SimpleNamespace(component="C1",event_type="ASSESSMENT",observation_id="O1",
                       payload={"credibility_label":"CLEAN"})
    points=_series([obs],[c1])
    assert len(points["raw"]) == 1
    assert len(points["c1_clean"]) == 1
    assert points["golden"] == []


def test_local_evidence_api_disabled_by_default(monkeypatch):
    monkeypatch.delenv("GEONEX_UI_PREVIEW_ENABLED", raising=False)
    client=TestClient(app, client=("127.0.0.1",4321))
    assert client.get("/api/v1/bootstrap/evidence/integrity").status_code == 404
    monkeypatch.setenv("GEONEX_UI_PREVIEW_ENABLED","1")
    monkeypatch.delenv("GEONEX_OBSERVABILITY_DB_ENABLED", raising=False)
    value=client.get("/api/v1/bootstrap/evidence/security").json()
    assert value["status"] == "NOT_CONNECTED"
    assert value["security"] is None
    assert value["is_live"] is False
    assert client.get("/api/v1/bootstrap/evidence/not-a-page").status_code == 400
    assert client.get("/api/v1/bootstrap/evidence/security?source=UNTRUSTED").status_code == 400
    remote=TestClient(app, client=("203.0.113.5",4321))
    assert remote.get("/api/v1/bootstrap/evidence/security").status_code == 404
