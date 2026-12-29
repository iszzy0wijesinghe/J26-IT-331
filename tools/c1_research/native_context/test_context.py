import tempfile
import unittest
from pathlib import Path

from context import PEERS, START, STEP, context, number, read_peers, stamp


class Tests(unittest.TestCase):
    def setUp(self):
        self.t = START + 12 * STEP
        self.data = {self.t - i * STEP: {p: 40 for p in PEERS} for i in range(1, 13)}
        self.data[self.t] = dict(zip(PEERS, [41, 42, 43, 44], strict=True))

    def test_consensus(self):
        r = context(self.t, 5, self.data)
        self.assertEqual(r["peer_consensus"], 2.5)
        self.assertEqual(r["peer_mad"], 1)
        self.assertEqual(r["target_minus_consensus"], 2.5)

    def test_future(self):
        a = context(self.t, 5, self.data)
        self.data[self.t + STEP] = {p: 99 for p in PEERS}
        self.assertEqual(a, context(self.t, 5, self.data))

    def test_current_excluded(self):
        self.assertEqual(context(self.t, 5, self.data)[PEERS[0] + "_change"], 1)

    def test_missing(self):
        self.data[self.t][PEERS[0]] = None
        self.assertEqual(context(self.t, 5, self.data)["peer_count"], 3)

    def test_stale(self):
        del self.data[self.t]
        self.assertIsNone(context(self.t, 5, self.data)["peer_consensus"])

    def test_minimum(self):
        self.data[self.t] = {PEERS[0]: 41}
        self.assertIsNone(context(self.t, 5, self.data)["peer_consensus"])

    def test_cold(self):
        self.assertEqual(context(self.t, 5, {self.t: self.data[self.t]})["peer_count"], 0)

    def test_missing_target(self):
        self.assertIsNone(context(self.t, None, self.data)["target_minus_consensus"])

    def test_isolation(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.csv"
            p.write_text(
                "datetime,"
                + ",".join(PEERS)
                + ",5_5TE_20cm_Moisture\n"
                + START.isoformat()
                + ",0.4,0.4,0.4,0.4,POISON\n"
            )
            self.assertEqual(len(read_peers(p)[START]), 4)

    def test_numeric(self):
        self.assertIsNone(number("", True))
        self.assertRaises(ValueError, number, "nan", True)

    def test_timezone(self):
        self.assertRaises(ValueError, stamp, "2021-01-01T00:00:00")

    def test_rise(self):
        self.assertEqual(context(self.t, 5, self.data)["peer_rise_fraction"], 0.75)
