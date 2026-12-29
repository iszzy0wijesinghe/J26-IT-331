import csv
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import native_features as n


def rows(values, slots=None):
    return [
        (
            {
                "record_id": str(i),
                "sensor_id": n.SENSOR,
                "observed_at": str(t),
                "value_provisional_pct": v,
            },
            t,
            v,
        )
        for i, v in zip(slots or range(len(values)), values, strict=False)
        for t in [n.START + timedelta(seconds=i * n.STEP)]
    ]


class ReplayTests(unittest.TestCase):
    def test_future(self):
        self.assertEqual(n.reconstruct(rows([1, 2, 3])), n.reconstruct(rows([1, 2, 3, 99]))[:3])

    def test_baseline(self):
        self.assertEqual(n.reconstruct(rows([1, 2, 3, 99]))[-1]["baseline_mean"], 2)

    def test_corruption(self):
        self.assertEqual(n.reconstruct(rows([40, 80, 42]))[-1]["previous_usable_value"], 80)

    def test_missing(self):
        r = n.reconstruct(rows([40, None, 42]))
        self.assertIsNone(r[1]["delta_pp_per_min"])
        self.assertEqual(r[2]["elapsed_seconds"], 3600)

    def test_gap(self):
        r = n.reconstruct(rows([1, 1], [0, 2]))[-1]
        self.assertEqual(r["equal_run_count"], 1)
        self.assertEqual(r["history_absent_slots"], 1)

    def test_missing_break(self):
        self.assertEqual(n.reconstruct(rows([1, None, 1]))[-1]["equal_run_count"], 1)

    def test_long_run(self):
        self.assertEqual(n.reconstruct(rows([1] * 30))[-1]["persistence_seconds"], 52200)

    def test_window(self):
        self.assertEqual(n.reconstruct(rows(list(range(14))))[-1]["baseline_mean"], 6.5)

    def test_cold(self):
        self.assertFalse(n.reconstruct(rows([1]))[0]["history_sufficient"])

    def test_extreme(self):
        self.assertEqual(n.reconstruct(rows([-5]))[0]["value_provisional_pct"], -5)

    def test_distribution(self):
        self.assertEqual(n.distribution([1, None, 3])["quantiles"]["0.5"], 2)

    def test_truth(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x"
            p.write_text(",".join(n.HEADER + ["fault_type"]) + "\n")
            self.assertRaises(ValueError, n.read_rows, p)

    def test_duplicate(self):
        self.check_rows([0, 0], False)

    def test_outside(self):
        self.check_rows([-1], False)

    def test_identity(self):
        self.check_rows([0, 1], True)

    def check_rows(self, slots, valid):
        import hashlib

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x"
            with p.open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(n.HEADER)
                for i in slots:
                    t = str(n.START + timedelta(seconds=i * n.STEP))
                    w.writerow(
                        [
                            hashlib.sha256(f"{n.SOURCE}|{n.SENSOR}|{t}".encode()).hexdigest(),
                            n.SENSOR,
                            t,
                            40,
                        ]
                    )
            if valid:
                self.assertEqual(len(n.read_rows(p)), len(slots))
            else:
                self.assertRaises(ValueError, n.read_rows, p)

    def test_pinned_run(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x"
            p.write_text("fixture")
            out = Path(d) / "out"
            self.assertRaises(ValueError, n.run, p, out)
            values = [40] * 8688
            values[10:14] = [None] * 4
            with (
                patch.object(n, "PIN", n.digest(p)),
                patch.object(n, "read_rows", return_value=rows(values)),
            ):
                report = n.run(p, out)
                self.assertEqual(report["missing_targets"], 4)
                self.assertEqual(report["features_sha256"], n.digest(out / "features.csv"))
                self.assertRaises(FileExistsError, n.run, p, out)


if __name__ == "__main__":
    unittest.main()
