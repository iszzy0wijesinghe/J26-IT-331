"""Exercise the existing PostgreSQL scenario and export only committed decisions."""

import json
import runpy
from pathlib import Path


def test_pp2_committed_export(tmp_path):
    from sqlalchemy import select, text

    path = Path("tests/integration/test_c1_runtime_composition_db.py").resolve()
    case = runpy.run_path(str(path))["test_actual_c4_worker_postgres"]
    ns = case.__globals__
    original = ns["inspect_results"]
    documents = []

    def inspect(session, table, plan):
        ids = original(session, table, plan)
        receipts = dict(
            session.execute(
                text(
                    "SELECT observation_id, processing_reference FROM pg_temp.c4_c1_delivery_receipts"
                )
            ).all()
        )
        for row in session.execute(select(table)):
            doc = json.loads(row.body)
            assert doc["accepted_id"] == plan.target.accepted_id
            assert receipts[doc["accepted_id"]] == doc["processing_reference"]
            assert doc["trace"]["source_origin"] == "SIMULATED"
            assert doc["assessment"]["assessment_id"] == row.aid
            documents.append(doc)
        return ids

    ns["inspect_results"] = inspect
    try:
        case(tmp_path)
    finally:
        ns["inspect_results"] = original
    assert len(documents) == len({d["observation_id"] for d in documents}) == 2
    Path("/tmp/committed.json").write_text(json.dumps(documents, allow_nan=False))
