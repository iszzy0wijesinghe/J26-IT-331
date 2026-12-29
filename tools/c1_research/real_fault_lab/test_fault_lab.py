import csv
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from fault_lab import END, SENSOR, START, corrupt, digest, inspect, read_series, run


class Tests(unittest.TestCase):
    def test_spike_bias(self):
        v = [40, 41, 42, 43]
        self.assertEqual(corrupt(v, "spike"), [45, 41, 42, 43])
        self.assertEqual(corrupt(v, "bias"), [45, 46, 47, 48])

    def test_negative(self):
        self.assertEqual(corrupt([40, 41], "bias", direction=-1), [35, 36])
        self.assertEqual(corrupt([40, 41], "drift", direction=-1), [40, 36])

    def test_drift(self):
        self.assertEqual(corrupt([40] * 3, "drift"), [40, 42.5, 45])

    def test_stuck(self):
        self.assertEqual(corrupt([40, 41, 42], "stuck"), [40] * 3)

    def test_flat(self):
        self.assertEqual(corrupt([40] * 3, "stuck"), [40] * 3)

    def test_noise(self):
        self.assertEqual(corrupt([40] * 4, "noise"), corrupt([40] * 4, "noise"))
        self.assertNotEqual(corrupt([40] * 4, "noise"), corrupt([40] * 4, "noise", seed=2))

    def test_quantization(self):
        self.assertEqual(corrupt([40.2, 40.8], "quantization"), [40, 41])

    def test_dropout(self):
        self.assertEqual(corrupt([40, 41], "dropout"), [None, None])

    def test_range(self):
        self.assertEqual(corrupt([40], "out_of_range"), [105])
        self.assertEqual(corrupt([40], "out_of_range", direction=-1), [-5])

    def test_accidental_range(self):
        with self.assertRaises(ValueError):
            corrupt([99], "bias")

    def test_invalid(self):
        with self.assertRaises(ValueError):
            corrupt([float("nan")], "bias")
        with self.assertRaises(ValueError):
            corrupt([40], "drift")

    def fixture(self, p, flat=False):
        with p.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["datetime", SENSOR])
            t = datetime.fromisoformat(START)
            w.writerow(["2020-12-31T23:30:00+00:00", 0.4])
            w.writerows(
                (
                    (t + timedelta(minutes=30 * i)).isoformat(),
                    "" if i == 10 else 0.4 if flat else 0.4 + (i % 9) * 0.002,
                )
                for i in range(160)
            )
            w.writerow([END, 0.9])

    def test_integration(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.csv"
            self.fixture(p)
            h = digest(p)
            a = run(p, Path(d) / "a", h)
            b = run(p, Path(d) / "b", h)
            self.assertEqual(a, b)
            self.assertEqual(a["rows"], 160)
            self.assertEqual(a["window_rows"], 29)
            self.assertEqual(len(a["episodes"]), 8)
            self.assertEqual(digest(p), h)
            with (Path(d) / "a/truth.csv").open() as f:
                truth = list(csv.DictReader(f))
            with (Path(d) / "a/observations.csv").open() as f:
                obs = list(csv.DictReader(f))
            self.assertEqual(len({r["record_id"] for r in truth}), 29)
            self.assertEqual(sum(r["changed"] == "True" for r in truth), a["changed_rows"])
            self.assertNotIn("fault_type", obs[0])
            self.assertEqual(sum(r["value_provisional_pct"] == "" for r in obs), 5)
            self.assertEqual(sum(r["fault_type"] == "spike" for r in truth), 1)
            self.assertTrue(all(r["observed_at"] < END for r in obs))
            self.assertEqual(inspect(read_series(p, h))["missing"], 1)
            with self.assertRaises(ValueError):
                read_series(p, "0" * 64)
            with self.assertRaises(FileExistsError):
                run(p, Path(d) / "a", h)

    def test_flat_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.csv"
            self.fixture(p, True)
            with self.assertRaisesRegex(ValueError, "stuck"):
                run(p, Path(d) / "out", digest(p))
            self.assertFalse((Path(d) / "out").exists())


if __name__ == "__main__":
    unittest.main()
