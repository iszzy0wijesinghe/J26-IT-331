import unittest

from tools.c1_research.benchmark_1713.experiment import features, inject


class Tests(unittest.TestCase):
    def test_causal(self):
        v = [[40 + j * 0.01 + k for k in range(5)] for j in range(30)]
        a = features(v, 15, 0)
        v[16] = [99] * 5
        self.assertEqual(a, features(v, 15, 0))

    def test_current_excluded(self):
        v = [[40] * 5 for _ in range(15)]
        v[14][0] = 50
        self.assertEqual(features(v, 14, 0)[3], 0)
        self.assertEqual(features(v, 14, 0)[-1], 10)

    def test_missing(self):
        v = [[40] * 5 for _ in range(15)]
        v[14] = [None] * 5
        self.assertIsNone(features(v, 14, 0)[9])

    def test_injection(self):
        v = [[40 + (j % 17) * 0.1 for _ in range(5)] for j in range(4344)]
        a, t, e = inject(v, 1713, 1)
        self.assertEqual((a, t, e), inject(v, 1713, 1))
        self.assertEqual(len(e), 120)
        self.assertTrue(all(a[j][s] == z[4] and z[5] == (z[3] != z[4]) for (j, s), z in t.items()))
        self.assertTrue(
            all(v[j][s] == a[j][s] for j in range(len(v)) for s in range(5) if (j, s) not in t)
        )
