"""Opt-in: real pinned classifier and C1.5, simulated measurements, no writes."""

import json
import os
import runpy
from pathlib import Path
from unittest import TestCase, skipUnless

from components.c1_credibility.assessment_service import (
    AssessmentRequest,
    AssessmentService,
    require_assessed,
)
from components.c1_credibility.feature_schema import FEATURE_NAMES, MODEL_VERSION
from components.c1_credibility.inference_adapter import verify_artifacts
from components.c1_credibility.runtime_features import assemble_runtime_features
from shared.enums import AssessmentContext, SourceOrigin

DIRECTORY = os.environ.get("C1_XGB_ARTIFACT_DIR")


@skipUnless(DIRECTORY, "Native test requires an approved runtime and C1_XGB_ARTIFACT_DIR")
class TestNativeAssessment(TestCase):
    def test_service_matches_classifier(self):
        import pandas as pd
        import xgboost as xgb

        root = Path(DIRECTORY)
        identity = verify_artifacts(root)
        reference = xgb.XGBClassifier(n_jobs=1)
        reference.load_model(bytearray((root / f"{MODEL_VERSION}.json").read_bytes()))
        self.assertEqual(reference.best_iteration, 98)
        self.assertEqual(identity.iteration_range, (0, 99))
        self.assertEqual(reference.get_booster().num_boosted_rounds(), 100)
        service = AssessmentService(root)
        manifest = json.loads((root / f"{MODEL_VERSION}_manifest.json").read_bytes())
        fixture = runpy.run_path(
            str(Path(__file__).parents[1] / "unit" / "test_c1_runtime_features.py")
        )
        max_error = 0.0
        values = (0, 4, 20, 30, 35, 39, 40, 40.05, 41.5, 44, 50, 60, 80, 100)
        for i, value in enumerate(values):
            d = fixture["example"]()
            d["manifest"] = manifest
            d["packet"].measurements[0].value = value
            d["observation"].value = value
            d["observation"].observation_id = f"synthetic-input-{i}"
            d["packet"].packet_id = d["observation"].packet_id = f"sim-packet-{i}"
            runtime = assemble_runtime_features(**d)
            frame = pd.DataFrame([runtime.model_vector()], columns=FEATURE_NAMES)
            auto = reference.predict_proba(frame)[0]
            explicit = reference.predict_proba(frame, iteration_range=(0, 99))[0]
            index = int(reference.predict(frame)[0])
            q = AssessmentRequest(
                assessment_id=f"fixture-{i}",
                c4_assessment_id=f"sim-c4-{i}",
                assessment_context=AssessmentContext.RETROSPECTIVE,
                **d,
            )
            result = require_assessed(service.assess(q))
            a = result.assessment
            self.assertEqual(result.model, identity)
            self.assertEqual(result.evidence.source_origin, SourceOrigin.SIMULATED)
            self.assertEqual(result.evidence.observation_id, q.observation.observation_id)
            self.assertEqual(a.credibility_label.value, manifest["target_classes"][index])
            self.assertAlmostEqual(a.confidence, float(max(auto)), delta=1e-6)
            for label, p, e in zip(manifest["target_classes"], auto, explicit, strict=True):
                self.assertAlmostEqual(float(p), float(e), delta=1e-6)
                max_error = max(max_error, abs(float(p) - a.class_probabilities[label]))
        self.assertLessEqual(max_error, 1e-6)
        print(f"Native V2 on {len(values)} simulated rows: max probability error {max_error:.3g}")
