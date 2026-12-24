"""Standalone C1 tests. Also discoverable by pytest."""

from dataclasses import FrozenInstanceError
from unittest import TestCase

from components.c1_credibility.feature_schema import (
    CLASS_NAMES,
    FEATURE_NAMES,
    LABEL_MAPPING,
    MODEL_VERSION,
    C1FeatureRow,
    IncompleteFeaturesError,
    validate_manifest,
)

# Independent fixture in the order recorded by the previous V2 manifest.
SAMPLE = {
    "value": 42.0,
    "delta_prev_pct_per_min": -0.2,
    "baseline_mean": 43.5,
    "baseline_std": 0.4,
    "value_minus_baseline": -1.5,
    "stuck_run_len": 1,
    "rain_15m_mm": 0.0,
    "rain_1h_mm": 2.5,
    "rain_3h_mm": 7.0,
    "steps_since_rain": 4,
    "n_neighbours_fresh": 2,
    "neighbour_consensus_change": -0.1,
    "target_minus_consensus": -0.1,
    "neighbour_change_spread": 0.3,
    "neighbour_rise_agree_frac": 0.5,
    "device_voltage": 3.7,
    "history_obs": 12,
}
MANIFEST = {
    "model_version": "c1_xgboost_v2_realistic",
    "features": list(SAMPLE),
    "n_features": 17,
    "target_classes": ["CLEAN", "ANOMALY", "VALID_EVENT"],
    "label_mapping": {"CLEAN": 0, "ANOMALY": 1, "VALID_EVENT": 2},
}


class TestFeatureSchema(TestCase):
    def test_model_specification(self):
        self.assertEqual(MODEL_VERSION, MANIFEST["model_version"])
        self.assertEqual(FEATURE_NAMES, tuple(SAMPLE))
        self.assertEqual(len(set(FEATURE_NAMES)), 17)
        self.assertEqual(list(CLASS_NAMES), MANIFEST["target_classes"])
        self.assertEqual(dict(LABEL_MAPPING), MANIFEST["label_mapping"])
        validate_manifest({**MANIFEST, "best_iteration": 98})

    def test_manifest_mismatch(self):
        for key, wrong in (
            ("features", list(reversed(SAMPLE))),
            ("model_version", "v1"),
            ("n_features", 16),
            ("target_classes", ["ANOMALY", "CLEAN", "VALID_EVENT"]),
            ("label_mapping", {"CLEAN": 1, "ANOMALY": 0, "VALID_EVENT": 2}),
            ("label_mapping", {"CLEAN": False, "ANOMALY": 1, "VALID_EVENT": 2}),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                validate_manifest({**MANIFEST, key: wrong})

    def test_missing_manifest_field(self):
        with self.assertRaisesRegex(ValueError, "features"):
            validate_manifest({"model_version": MODEL_VERSION})

    def test_model_order(self):
        row = C1FeatureRow(dict(reversed(SAMPLE.items())))
        self.assertEqual(row.model_vector(), tuple(SAMPLE.values()))
        self.assertTrue(all(isinstance(v, float) for v in row.model_vector()))

    def test_immutable_snapshot(self):
        source = SAMPLE.copy()
        row = C1FeatureRow(source)
        self.assertEqual(source, SAMPLE)
        source["value"] = 100
        self.assertEqual(row.model_vector()[0], 42.0)
        with self.assertRaises(FrozenInstanceError):
            row.values = ()

    def test_omitted_feature_is_schema_error(self):
        source = SAMPLE.copy()
        del source["device_voltage"]
        with self.assertRaisesRegex(ValueError, "device_voltage"):
            C1FeatureRow(source)

    def test_metadata_and_labels_are_excluded(self):
        for name in ("observation_id", "credibility_label", "source_origin", "dt_s"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                C1FeatureRow({**SAMPLE, name: 1})

    def test_measured_zero_is_preserved(self):
        row = C1FeatureRow(SAMPLE)
        self.assertEqual(row.missing, ())
        self.assertEqual(row.model_vector()[6], 0.0)

    def test_unavailable_context_blocks_prediction(self):
        source = dict(SAMPLE, neighbour_consensus_change=None, rain_15m_mm=None)
        row = C1FeatureRow(source)
        self.assertIsNone(row.values[6])
        self.assertEqual(row.missing, ("rain_15m_mm", "neighbour_consensus_change"))
        with self.assertRaises(IncompleteFeaturesError) as error:
            row.model_vector()
        self.assertEqual(error.exception.missing, row.missing)

    def test_missing_target_cannot_be_scored(self):
        row = C1FeatureRow(dict(SAMPLE, value=None))
        self.assertEqual(row.missing, ("value",))
        with self.assertRaises(IncompleteFeaturesError):
            row.model_vector()

    def test_non_numeric_inputs(self):
        for value in (True, False, "42", []):
            with self.subTest(value=value), self.assertRaises(TypeError):
                C1FeatureRow(dict(SAMPLE, value=value))

    def test_nonfinite_inputs(self):
        for value in (float("nan"), float("inf"), float("-inf"), 10**400):
            with self.subTest(value=value), self.assertRaises(ValueError):
                C1FeatureRow(dict(SAMPLE, value=value))

    def test_invalid_domains(self):
        for key, value in (
            ("history_obs", -1),
            ("n_neighbours_fresh", 1.5),
            ("rain_1h_mm", -0.1),
            ("baseline_std", -1),
            ("neighbour_rise_agree_frac", 1.01),
            ("neighbour_rise_agree_frac", -0.01),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                C1FeatureRow({**SAMPLE, key: value})

    def test_fraction_boundaries(self):
        for fraction in (0, 1):
            row = C1FeatureRow(dict(SAMPLE, neighbour_rise_agree_frac=fraction))
            self.assertEqual(row.model_vector()[14], fraction)
