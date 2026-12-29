"""Opt-in genuine model test with accepted simulated history; no database."""

import json
import os
import runpy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from components.c1_credibility import context_provider as cp
from components.c1_credibility import handoff_processor as hp
from components.c1_credibility.assessment_service import AssessmentBlocked
from components.c1_credibility.inference_adapter import C1InferenceAdapter, verify_artifacts
from components.c1_credibility.runtime_features import assemble_runtime_features
from shared.enums import SourceOrigin

DIRECTORY = os.getenv("C1_XGB_ARTIFACT_DIR")


@pytest.mark.skipif(not DIRECTORY, reason="Opt-in genuine XGBoost with approved artifacts")
def test_native_context_to_callback():
    root = Path(DIRECTORY)
    identity = verify_artifacts(root)
    f = runpy.run_path(str(Path(__file__).parents[1] / "unit" / "test_c1_context_provider.py"))
    plan, r = f["fixture"]()
    manifest = json.loads((root / "c1_xgboost_v2_realistic_manifest.json").read_bytes())
    plan = replace(plan, manifest_json=json.dumps(manifest))
    item = SimpleNamespace(
        packet=plan.target.packet,
        observation_id=plan.target.accepted_id,
        c4_assessment_id=plan.target.c4_assessment_id,
    )
    service = hp.AssessmentService(root)
    stage = Mock(return_value="fixture-reference-only")
    session = Mock()
    b = cp.ContextBindings(cp.InMemoryPlanSource((plan,)), stage)
    processor = hp.C1Processor(service, b, SourceOrigin.SIMULATED)
    ctx = b.context(session, b.resolve(session, item), r)
    expected = assemble_runtime_features(
        packet=item.packet,
        observation=r.observation,
        available_at=plan.target.available_at,
        as_of=plan.as_of,
        **{k: getattr(ctx, k) for k in hp.Context.__annotations__ if k != "assessment_id"},
    )
    assert expected.model_vector() == f["FIX"]["EXPECTED"]
    reference = C1InferenceAdapter(root).predict(expected)
    with patch.object(hp, "_persist"), patch.object(hp, "_publish") as publish:
        assert processor(session, item) == "fixture-reference-only"
        assert processor(session, item) == "fixture-reference-only"
    batches = [c.args[1] for c in stage.call_args_list]
    for batch in batches:
        result = batch.results[0]
        assert result.model == identity
        assert result.assessment.observation_id == r.observation.observation_id
        assert result.assessment.credibility_label == reference.credibility_label
        assert (
            result.assessment.class_probabilities
            == reference.assessment_fields()["class_probabilities"]
        )
        assert result.evidence.source_origin == SourceOrigin.SIMULATED
    assert (
        batches[0].results[0].assessment.assessment_id
        == batches[1].results[0].assessment.assessment_id
    )
    assert publish.call_count == 2
    print(
        "Actual native model, simulated accepted context:",
        batches[0].results[0].assessment.credibility_label,
        batches[0].results[0].assessment.class_probabilities,
    )

    cold = replace(plan, snapshot=cp.Snapshot(reference="cold", accepted=()))
    stage.reset_mock()
    processor = hp.C1Processor(
        service, cp.ContextBindings(cp.InMemoryPlanSource((cold,)), stage), SourceOrigin.SIMULATED
    )
    with patch.object(hp, "_persist") as persist, patch.object(hp, "_publish") as publish:
        with pytest.raises(AssessmentBlocked):
            processor(session, item)
    stage.assert_not_called()
    persist.assert_not_called()
    publish.assert_not_called()
