import unittest

import numpy as np
import pandas as pd
from study import features, inject, metrics, population


class StudyTests(unittest.TestCase):
    def test_future_invariance(self):
        x = pd.DataFrame({"a": np.arange(80.0), "b": np.arange(80.0), "c": np.arange(80.0)})
        y = x.copy()
        y.iloc[60:] = 999
        a = features(x)
        b = features(y)
        pd.testing.assert_frame_equal(a[a.time < 60], b[b.time < 60])

    def test_injection_isolation(self):
        x = pd.DataFrame(
            {"a": 40 + np.sin(np.arange(4000) / 7)},
            index=pd.date_range("2021-01-01", periods=4000, freq="30min", tz="UTC"),
        )
        before = x.copy()
        y, t = inject(x, 17160)
        pd.testing.assert_frame_equal(x, before)
        self.assertFalse(t.duplicated(["time", "sensor"]).any())
        self.assertEqual(int(t.changed.sum()), int((x != y).sum().sum()))

    def test_missing_peer(self):
        x = pd.DataFrame({"a": np.arange(60.0), "b": np.nan, "c": np.nan})
        f = features(x)
        self.assertTrue(f.loc[f.sensor == "a", "peer_consensus"].isna().all())

    def test_matched_target_and_hidden_truth(self):
        frame = pd.DataFrame(
            {"a": 40 + np.sin(np.arange(4000) / 7), "b": 30 + np.cos(np.arange(4000) / 9)},
            index=pd.date_range("2021-01-01", periods=4000, freq="30min", tz="UTC"),
        )
        all_rows, _, _ = population(frame, 17160)
        selected, corrupted, truth = population(frame, 17160, target="b")
        pd.testing.assert_frame_equal(selected, all_rows[all_rows.sensor == "b"])
        self.assertGreaterEqual(selected.time.min(), frame.index[48])
        self.assertEqual(int(selected.label.sum()), int(truth[truth.sensor == "b"].changed.sum()))
        self.assertFalse(
            {
                "changed",
                "original",
                "episode",
                "family",
                "label",
                "amplitude",
                "corrupted",
            }.intersection(features(corrupted).columns)
        )

    def test_two_peer_minimum(self):
        frame = pd.DataFrame({"a": np.arange(60.0), "b": np.arange(60.0), "c": np.arange(60.0)})
        frame.loc[59, "c"] = np.nan
        rows = features(frame)
        target = rows[rows.sensor == "a"].set_index("time")
        self.assertTrue(np.isfinite(target.loc[58, "peer_consensus"]))
        self.assertTrue(pd.isna(target.loc[59, "peer_consensus"]))

    def test_metrics(self):
        r = metrics([0, 0, 1, 1], np.array([0.1, 0.8, 0.2, 0.9]), 0.5)
        self.assertEqual(r["matrix"], [[1, 1], [1, 1]])


if __name__ == "__main__":
    unittest.main()
