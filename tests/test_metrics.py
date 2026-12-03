"""Unit tests verifying academic statistical & information-theoretic primitives."""

from __future__ import annotations

import math
import unittest

from tieba_scholar.analytics.metrics import (
    benjamini_hochberg_fdr,
    burstiness_index,
    chi2_two_proportions,
    descriptive_stats,
    gini_coefficient,
    herfindahl_index,
    pielou_evenness,
    pmi_and_lift,
    shannon_entropy,
    wilson_ci,
)


class TestAcademicMetrics(unittest.TestCase):
    def test_wilson_ci_bounds(self) -> None:
        p, lo, hi = wilson_ci(50, 100)
        self.assertAlmostEqual(p, 0.5, places=4)
        self.assertTrue(0.39 < lo < 0.5 < hi < 0.61)
        p0, lo0, hi0 = wilson_ci(0, 10)
        self.assertEqual(p0, 0.0)
        self.assertEqual(lo0, 0.0)
        self.assertGreater(hi0, 0.0)

    def test_entropy_evenness_hhi(self) -> None:
        # Uniform over 4 categories -> H = 2 bits, J = 1.0, HHI = 0.25
        self.assertAlmostEqual(shannon_entropy([10, 10, 10, 10]), 2.0, places=5)
        self.assertAlmostEqual(pielou_evenness([10, 10, 10, 10]), 1.0, places=5)
        self.assertAlmostEqual(herfindahl_index([10, 10, 10, 10]), 0.25, places=5)

    def test_gini_coefficient(self) -> None:
        self.assertAlmostEqual(gini_coefficient([10, 10, 10, 10]), 0.0, places=5)
        self.assertGreater(gini_coefficient([0, 0, 0, 100]), 0.7)

    def test_burstiness_regular_vs_bursty(self) -> None:
        regular_ts = [1000 * i for i in range(1, 20)]
        self.assertAlmostEqual(burstiness_index(regular_ts), -1.0, places=4)
        bursty_ts = [100, 101, 102, 103, 100000, 100001, 100002, 500000]
        self.assertGreater(burstiness_index(bursty_ts), 0.3)

    def test_pmi_chi2_fdr(self) -> None:
        pmi, lift = pmi_and_lift(co_count=20, count_a=40, count_b=40, total_users=100)
        self.assertAlmostEqual(lift, 1.25, places=4)
        self.assertAlmostEqual(pmi, math.log2(1.25), places=3)
        chi2, p_val = chi2_two_proportions(45, 50, 5, 50)
        self.assertGreater(chi2, 30.0)
        self.assertLess(p_val, 1e-6)
        q_vals = benjamini_hochberg_fdr([0.001, 0.02, 0.5])
        self.assertEqual(len(q_vals), 3)
        self.assertLess(q_vals[0], 0.01)
        self.assertLess(q_vals[1], 0.05)

    def test_descriptive_stats(self) -> None:
        s = descriptive_stats([1, 2, 3, 4, 5])
        self.assertEqual(s["count"], 5)
        self.assertAlmostEqual(s["median"], 3.0)
        self.assertAlmostEqual(s["iqr"], 2.0)


if __name__ == "__main__":
    unittest.main()
