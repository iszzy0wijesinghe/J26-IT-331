"""Simulated backend only. No native model calls or model files are required."""

import runpy
import sys
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from components.c1_credibility import inference_adapter as ia
from components.c1_credibility.feature_schema import CLASS_NAMES, FEATURE_NAMES, MODEL_VERSION
from components.c1_credibility.neighbour_features import NeighbourTopology
from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.enums import C1ContextStatus, C1CredibilityLabel, ProcessingStatus

FIX = runpy.run_path(str(Path(__file__).with_name("test_c1_runtime_features.py")))


def fake(scores):
    backend = Mock(return_value=scores)
    with (
        patch.object(ia, "_verified_bytes", return_value=b"fixture"),
        patch.object(ia, "_native", return_value=backend),
    ):
        return ia.C1InferenceAdapter(Path(".")), backend


class TestSimulatedPredictor(TestCase):
    def setUp(self):
        self.row = FIX["build"]()

    def test_exact_input(self):
        adapter, backend = fake([0.1, 0.8, 0.1])
        adapter.predict(self.row)
        backend.assert_called_once_with(FIX["EXPECTED"])

    def test_all_classes(self):
        for i, label in enumerate(("CLEAN", "ANOMALY", "VALID_EVENT")):
            p = [0.1] * 3
            p[i] = 0.8
            out = fake(p)[0].predict(self.row)
            self.assertIs(out.credibility_label, C1CredibilityLabel(label))
            self.assertEqual(out.confidence, 0.8)
            self.assertEqual(tuple(out.class_probabilities), tuple(CLASS_NAMES))

    def test_tie_first_class(self):
        out = fake([0.5, 0.5, 0])[0].predict(self.row)
        self.assertIs(out.credibility_label, C1CredibilityLabel.CLEAN)

    def test_contract(self):
        out = fake([0.2, 0.1, 0.7])[0].predict(self.row)
        assessment = C1CredibilityAssessment(
            **out.assessment_fields(),
            assessment_id="fixture",
            schema_version="1.0",
            generated_at=FIX["T"],
        )
        self.assertEqual(assessment.model_version, MODEL_VERSION)
        self.assertEqual(assessment.observation_id, self.row.observation_id)
        self.assertEqual(assessment.test_run_id, self.row.test_run_id)
        self.assertEqual(assessment.correlation_id, self.row.correlation_id)
        self.assertEqual(
            assessment.class_probabilities[assessment.credibility_label], assessment.confidence
        )
        self.assertEqual(out.voltage_reference, self.row.voltage_reference)

    def test_immutable_scores(self):
        out = fake([0, 1, 0])[0].predict(self.row)
        with self.assertRaises(TypeError):
            out.class_probabilities[C1CredibilityLabel.CLEAN] = 0.5

    def test_roundoff(self):
        out = fake([0.60000005, 0.3, 0.1])[0].predict(self.row)
        self.assertAlmostEqual(sum(out.class_probabilities.values()), 1, places=14)
        self.assertEqual(out.confidence, max(out.class_probabilities.values()))

    def test_bad_scores(self):
        for p in (
            [],
            None,
            [0, 0],
            [0, 0, 1, 0],
            [[0, 0, 1]],
            [1.1, -0.1, 0],
            [0, 0, 0],
            [0, 1, 0.001],
            [0, True, 0],
            [float("inf"), 0, 0],
            [float("nan"), 0, 0],
            ["1", 0, 0],
        ):
            with (
                self.subTest(p=p),
                self.assertRaisesRegex(ia.InferenceError, "INVALID_PROBABILITIES"),
            ):
                fake(p)[0].predict(self.row)

    def test_partial(self):
        topology = NeighbourTopology(FIX["A"], (FIX["B"], FIX["C"], FIX["D"]))
        out = fake([1, 0, 0])[0].predict(FIX["build"](topology=topology))
        self.assertIs(out.context_status, C1ContextStatus.PARTIAL)
        self.assertIn("NEIGHBOURS_UNAVAILABLE", out.reason_codes)

    def test_unready(self):
        adapter, backend = fake([1, 0, 0])
        for data in (
            dict(voltage_mapping=None),
            dict(moisture_history=[]),
            dict(rainfall_history=[]),
            dict(current_neighbours=[]),
        ):
            with self.subTest(fields=list(data)), self.assertRaises(ia.InferenceError) as error:
                adapter.predict(FIX["build"](**data))
            self.assertIs(error.exception.status, ProcessingStatus.INSUFFICIENT_DATA)
            self.assertTrue(error.exception.reasons)
        backend.assert_not_called()

    def test_numeric_but_blocked(self):
        adapter, backend = fake([1, 0, 0])
        for row in (
            replace(self.row, context_status=C1ContextStatus.STALE_CONTEXT),
            replace(self.row, voltage_reference=None),
            replace(self.row, blockers=("BLOCK",)),
        ):
            with self.assertRaises(ia.InferenceError):
                adapter.predict(row)
        backend.assert_not_called()

    def test_no_raw_feature_api(self):
        adapter, backend = fake([1, 0, 0])
        with self.assertRaises(ia.InferenceError):
            adapter.predict(self.row.diagnostics())
        backend.assert_not_called()

    def test_backend_failure(self):
        adapter, backend = fake(None)
        backend.side_effect = RuntimeError("native failure")
        with self.assertRaisesRegex(ia.InferenceError, "XGBOOST_PREDICT_FAILED"):
            adapter.predict(self.row)

    def test_float32_overflow(self):
        adapter, backend = fake([1, 0, 0])
        with (
            patch.object(ia.RuntimeFeatures, "model_vector", return_value=(1e100,) * 17),
            self.assertRaises(ia.InferenceError),
        ):
            adapter.predict(self.row)
        backend.assert_not_called()


class TestArtifactChecks(TestCase):
    def test_missing_model(self):
        with TemporaryDirectory() as d, self.assertRaisesRegex(ia.InferenceError, "MODEL_MISSING"):
            ia.C1InferenceAdapter(Path(d))

    def test_missing_manifest(self):
        with (
            patch.object(
                ia,
                "_read",
                side_effect=[
                    b"x",
                    ia.InferenceError(ProcessingStatus.MODEL_UNAVAILABLE, "MANIFEST_MISSING"),
                ],
            ),
            patch.object(ia, "_native") as native,
        ):
            with self.assertRaisesRegex(ia.InferenceError, "MANIFEST_MISSING"):
                ia.C1InferenceAdapter(Path("."))
            native.assert_not_called()

    def test_invalid_model_before_native_load(self):
        with TemporaryDirectory() as d, patch.object(ia, "_native") as native:
            (Path(d) / f"{MODEL_VERSION}.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ia.InferenceError, "MODEL_DIGEST_MISMATCH"):
                ia.C1InferenceAdapter(Path(d))
            native.assert_not_called()

    def test_wrong_digest_same_size(self):
        with TemporaryDirectory() as d:
            p = Path(d) / "manifest.json"
            p.write_bytes(b"{}")
            with self.assertRaisesRegex(ia.InferenceError, "MANIFEST_DIGEST_MISMATCH"):
                ia._read(p, 2, ia.MANIFEST_SHA256, "MANIFEST")

    def test_dependency_unavailable(self):
        with (
            patch.dict(sys.modules, {"xgboost": None, "numpy": None}),
            self.assertRaises(ia.InferenceError) as error,
        ):
            ia._native(b"fixture")
        self.assertIs(error.exception.status, ProcessingStatus.DEPENDENCY_UNAVAILABLE)

    def test_wrong_version(self):
        with (
            patch.dict(sys.modules, {"xgboost": Mock(__version__="other"), "numpy": Mock()}),
            self.assertRaisesRegex(ia.InferenceError, "VERSION_MISMATCH"),
        ):
            ia._native(b"fixture")

    def test_native_load_failure(self):
        xgb = Mock(__version__="3.4.1")
        xgb.Booster.return_value.load_model.side_effect = ValueError("invalid model")
        with (
            patch.dict(sys.modules, {"xgboost": xgb, "numpy": Mock()}),
            self.assertRaisesRegex(ia.InferenceError, "XGBOOST_LOAD_FAILED"),
        ):
            ia._native(b"fixture")

    def test_types_and_range(self):
        self.assertEqual([i for i, t in enumerate(ia.FEATURE_TYPES) if t == "int"], [5, 9, 10, 16])
        self.assertEqual(ia.ITERATION_RANGE, (0, 99))

    def test_metadata(self):
        manifest = dict(FIX["manifest"](), best_iteration=98)
        learner = dict(
            feature_names=list(FEATURE_NAMES),
            feature_types=list(ia.FEATURE_TYPES),
            learner_model_param=dict(num_feature="17", num_class="3", num_target="1"),
            gradient_booster=dict(name="gbtree", model=dict(iteration_indptr=list(range(101)))),
            objective=dict(name="multi:softprob"),
            attributes=dict(best_iteration="98"),
        )
        model = dict(version=[3, 4, 1], learner=learner)
        ia._check_metadata(model, manifest)
        for key, bad in (
            ("feature_types", ["float"] * 17),
            ("feature_names", list(reversed(FEATURE_NAMES))),
            ("objective", dict(name="multi:softmax")),
            ("attributes", dict(best_iteration="99")),
        ):
            with self.subTest(key=key), self.assertRaises(ia.InferenceError):
                ia._check_metadata(dict(model, learner={**learner, key: bad}), manifest)
        for key, bad in (("best_iteration", 99), ("label_mapping", {}), ("n_features", 16)):
            with self.subTest(key=key), self.assertRaises(ia.InferenceError):
                ia._check_metadata(model, {**manifest, key: bad})
