"""Reuse existing opt-in runtime fixtures; no production schema changes."""

import os
import runpy
from datetime import UTC, datetime
from pathlib import Path

import pytest

from components.c1_credibility import assessment_persistence as ap
from components.c1_credibility import core_handover as ch
from shared.enums import RecoveryProvenance, SourceOrigin

FILE = Path(__file__).with_name("test_c1_runtime_composition_db.py")


def exercise(monkeypatch, tmp_path, *, postgres):
    fixture = runpy.run_path(str(FILE))
    test = fixture[
        "test_actual_c4_worker_postgres" if postgres else "test_real_model_sqlite_callback"
    ]
    original_inspect = fixture["inspect_results"]

    def inspect(s, table, plan):
        import json

        from sqlalchemy import select

        from shared.contracts.c4_trust import C4TrustAssessment

        original_inspect(s, table, plan)
        store = ap.SQLStore(*table.c)
        now = datetime.now(UTC)
        if postgres:
            ref = ch.AcceptedReference(
                plan.target.packet.packet_id,
                plan.target.accepted_id,
                plan.target.c4_assessment_id,
                plan.target.accepted_at,
                plan.target.available_at,
            )
            assert (
                ch.read_accepted(
                    s,
                    ref,
                    zone_id=plan.target.packet.zone_id,
                    origin=SourceOrigin.SIMULATED,
                    test_run_id="demo",
                    as_of=now,
                    observed_through=plan.target.packet.observed_at,
                )
                == plan.target
            )
        for row in s.execute(select(table)).all():
            body = json.loads(row.body)
            o = body["trace"]["observation"]
            gate = C4TrustAssessment(
                schema_version="1.0",
                assessment_id=plan.target.c4_assessment_id,
                packet_id=o["packet_id"],
                device_id=o["device_id"],
                trust_label="TRUSTED",
                mandatory_security_pass=True,
                routing_outcome="ACCEPT",
                generated_at=plan.target.accepted_at,
                correlation_id=o["correlation_id"],
                test_run_id=o["test_run_id"],
            )
            handover = ch.read_handover(
                s,
                store,
                row.oid,
                gate,
                origin=SourceOrigin.SIMULATED,
                test_run_id="demo",
                provenance=RecoveryProvenance.DIRECT,
                c1_visible_at=now,
                as_of=now,
            )
            assert handover.document.assessment_id == row.aid
            assert handover.accepted_id == plan.target.accepted_id
            assert handover.eligibility.diagnostic_context
            print("Committed C1 handover:", row.oid, handover.eligibility.reason)
        return set()

    monkeypatch.setitem(test.__globals__, "inspect_results", inspect)
    test(tmp_path)


@pytest.mark.skipif(os.getenv("C1_RUN_COMPOSITION_SQLITE") != "1", reason="Opt-in native SQLite")
def test_committed_handover_sqlite(monkeypatch, tmp_path):
    exercise(monkeypatch, tmp_path, postgres=False)


@pytest.mark.skipif(os.getenv("C1_RUN_COMPOSITION_PG") != "1", reason="Opt-in disposable PG")
def test_committed_handover_postgres(monkeypatch, tmp_path):
    exercise(monkeypatch, tmp_path, postgres=True)
