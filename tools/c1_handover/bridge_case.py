
import runpy
from pathlib import Path
from datetime import timedelta
from dataclasses import replace
import pytest
from components.c1_credibility import core_handover as ch
from components.c3_forecasting.golden_reader import GoldenRecord
from shared.contracts.golden_timeline import GoldenObservation
from shared.enums import SourceOrigin

def test_native_cutoff_and_scope(tmp_path,monkeypatch):
    native=runpy.run_path(str(Path("tests/integration/test_c1_core_handover_native.py").resolve()))
    read=ch.read_handover
    seen={}
    def observe(session,store,oid,gate,**kw):
        h=read(session,store,oid,gate,**kw)
        o,a=h.observation,h.assessment
        assert oid not in seen and o.observation_id==oid==a.observation_id
        assert o.test_run_id==gate.test_run_id==a.test_run_id=="demo"
        assert o.source_origin==SourceOrigin.SIMULATED
        assert h.trust.assessment_id==gate.assessment_id
        assert h.eligibility.diagnostic_context
        expected=a.credibility_label.value in ("CLEAN","VALID_EVENT")
        assert h.eligibility.golden_candidate==expected
        for change in [dict(test_run_id="other"),dict(origin=SourceOrigin.SYNTHETIC),
                       dict(as_of=h.c1_visible_at-timedelta(microseconds=1))]:
            with pytest.raises(ch.BlockedPacket):
                read(session,store,oid,gate,**{**kw,**change})
        again=read(session,store,oid,gate,**kw)
        assert again.document==h.document and again.eligibility==h.eligibility
        # In-memory contract input only. Never persist a Golden record.
        available=h.c1_visible_at+timedelta(seconds=1)
        stored=available+timedelta(seconds=1)
        g=GoldenObservation(schema_version="1.0",golden_observation_id="fixture-"+oid,
            source_observation_id=oid,zone_id=o.zone_id,device_id=o.device_id,
            sensor_instance_id=o.sensor_instance_id,observed_at=o.observed_at,
            available_at=available,value=o.value,unit=o.unit,recovery_provenance="DIRECT",
            trust_label=gate.trust_label,credibility_label=a.credibility_label,is_estimated=False,
            c4_assessment_id=gate.assessment_id,c1_assessment_id=a.assessment_id,
            correlation_id=o.correlation_id,test_run_id=o.test_run_id)
        rec=GoldenRecord("fixture-"+oid,o.source_origin,stored,g)
        assert rec.is_eligible==expected
        assert not rec.is_available_as_of(available)
        assert rec.is_available_as_of(stored)
        assert not replace(rec,stored_at=available).is_available_as_of(h.c1_visible_at)
        assert g.value==o.value and g.unit==o.unit
        seen[oid]=(a.assessment_id,h.accepted_id)
        print("SIMULATED contract only",oid,a.credibility_label.value,expected)
        return h
    monkeypatch.setattr(ch,"read_handover",observe)
    native["exercise"](monkeypatch,tmp_path,postgres=False)
    assert len(seen)==2 and len({v[0] for v in seen.values()})==2
    assert len({v[1] for v in seen.values()})==1
