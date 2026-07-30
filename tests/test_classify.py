"""Guardrail 8: demand classification via ADI / CV^2."""
import unittest

import context  # noqa: F401

from reorder_point_calc.classify import classify


class TestClassify(unittest.TestCase):
    def test_smooth(self):
        c = classify([10, 12, 9, 11, 10, 12, 11, 10])
        self.assertEqual(c.demand_class, "smooth")
        self.assertAlmostEqual(c.adi, 1.0)
        self.assertFalse(c.use_empirical)

    def test_intermittent_known_answer(self):
        # 10 periods, 3 with demand of the same size:
        # ADI = 10/3 = 3.333 > 1.32; CV^2 = 0 (constant sizes)
        c = classify([0, 0, 5, 0, 0, 5, 0, 0, 5, 0])
        self.assertEqual(c.demand_class, "intermittent")
        self.assertAlmostEqual(c.adi, 10 / 3)
        self.assertAlmostEqual(c.cv2, 0.0)
        self.assertTrue(c.use_empirical)

    def test_lumpy_known_answer(self):
        # nonzero sizes [5, 9, 1]: mean 5, sample std 4, CV^2 = 0.64 > 0.49
        c = classify([0, 0, 5, 0, 0, 0, 9, 0, 1, 0])
        self.assertEqual(c.demand_class, "lumpy")
        self.assertAlmostEqual(c.adi, 10 / 3)
        self.assertAlmostEqual(c.cv2, 0.64)
        self.assertTrue(c.use_empirical)

    def test_erratic_bucketed_as_lumpy(self):
        # Demand every period (ADI = 1) but wildly varying sizes:
        # classically 'erratic'; we bucket it as lumpy because the normal
        # approximation is equally unsafe.
        c = classify([1, 40, 2, 35, 1, 50, 3, 45])
        self.assertEqual(c.demand_class, "lumpy")
        self.assertAlmostEqual(c.adi, 1.0)
        self.assertGreater(c.cv2, 0.49)

    def test_single_sale_no_crash(self):
        c = classify([3.0, 0.0, 0.0])
        self.assertEqual(c.cv2, 0.0)  # cannot estimate size variance from 1 obs
        self.assertAlmostEqual(c.adi, 3.0)

    def test_all_zero_raises(self):
        with self.assertRaises(ValueError):
            classify([0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
