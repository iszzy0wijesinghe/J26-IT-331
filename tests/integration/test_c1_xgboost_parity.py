"""Opt-in native comparison with the original XGBClassifier/pandas prediction path.

Point C1_XGB_ARTIFACT_DIR at exact Git blobs from the pinned revision.
Omitting it skips this suite. Explicit selection MUST fail on missing dependencies.
Never substitute a test double or fill missing inputs in this file.
"""

import json
import os
import runpy
from pathlib import Path
from unittest import TestCase, skipUnless

from components.c1_credibility.feature_schema import FEATURE_NAMES, MODEL_VERSION
from components.c1_credibility.inference_adapter import C1InferenceAdapter, verify_artifacts
from components.c1_credibility.runtime_features import assemble_runtime_features

DIRECTORY = os.environ.get("C1_XGB_ARTIFACT_DIR")


@skipUnless(DIRECTORY, "Opt-in only: set C1_XGB_ARTIFACT_DIR for actual XGBoost")
class TestNativeParity(TestCase):
    def test_reference_classifier(self):
        import pandas as pd
        import xgboost as xgb

        root = Path(DIRECTORY)
        verify_artifacts(root)
        adapter = C1InferenceAdapter(root)
        manifest = json.loads((root / f"{MODEL_VERSION}_manifest.json").read_bytes())
        fixture = runpy.run_path(
            str(Path(__file__).parents[1] / "unit" / "test_c1_runtime_features.py")
        )
        # Explicit V2 bytes. The old service's default file was V1.
        reference = xgb.XGBClassifier(n_jobs=1)
        reference.load_model(bytearray((root / f"{MODEL_VERSION}.json").read_bytes()))
        self.assertEqual(reference.best_iteration, 98)
        self.assertEqual(reference.get_booster().num_boosted_rounds(), 100)
        self.assertEqual(reference.get_booster().feature_names, list(FEATURE_NAMES))
        # All inputs simulated. This checks execution parity only, never field accuracy.
        rows = []
        for value in (0, 4, 20, 30, 35, 39, 40, 40.05, 41.5, 44, 50, 60, 80, 100):
            d = fixture["example"]()
            d["packet"].measurements[0].value = value
            d["observation"].value = value
            d["manifest"] = manifest
            rows.append(assemble_runtime_features(**d))
        frame = pd.DataFrame([r.model_vector() for r in rows], columns=FEATURE_NAMES)
        # Automatic early stopping range is intentional on this side of the comparison.
        probabilities = reference.predict_proba(frame)
        labels = reference.predict(frame)
        self.assertEqual(probabilities.shape, (len(rows), 3))
        for row, expected, index in zip(rows, probabilities, labels, strict=True):
            result = adapter.predict(row)
            self.assertEqual(result.credibility_label.value, manifest["target_classes"][int(index)])
            for name, score in zip(manifest["target_classes"], expected, strict=True):
                self.assertAlmostEqual(result.class_probabilities[name], float(score), delta=1e-6)
            self.assertAlmostEqual(result.confidence, float(max(expected)), delta=1e-6)
