"""Guardrails 5, 6, 7, 8, 9, 10, 11, 12, 13 - known-answer math tests."""
import datetime
import math
import unittest

import context  # noqa: F401

from reorder_point_calc.calc import (
    Config,
    check_service_level,
    compute_sku,
    quantile_type1,
)
from reorder_point_calc.loader import SkuParams
from reorder_point_calc.series import DemandSeries

D = datetime.date(2026, 1, 1)


def series(values, period_days=1, dup=0, neg=0):
    end = D + datetime.timedelta(days=period_days * (len(values) - 1))
    return DemandSeries(sku="T", start=D, end=end, period_days=period_days,
                        values=[float(v) for v in values], dup_rows=dup, neg_clipped=neg)


def params(lt_mean=4, lt_std=1, moq=0, case=1, on_hand=0, on_order=0, defaulted=False):
    return SkuParams(sku="T", lead_time_mean=lt_mean, lead_time_std=lt_std,
                     lt_std_defaulted=defaulted, moq=moq, case_pack=case,
                     on_hand=on_hand, on_order=on_order)


class TestServiceLevelBounds(unittest.TestCase):
    """Guardrail 10."""

    def test_one_rejected_with_infinite_stock_explanation(self):
        msg = check_service_level(1.0)
        self.assertIsNotNone(msg)
        self.assertIn("infinite", msg)

    def test_bounds(self):
        self.assertIsNotNone(check_service_level(0.50))
        self.assertIsNotNone(check_service_level(0.30))
        self.assertIsNotNone(check_service_level(0.99995))
        self.assertIsNone(check_service_level(0.95))
        self.assertIsNone(check_service_level(0.9999))


class TestQuantile(unittest.TestCase):
    def test_type1_known_answers(self):
        vals = [float(x) for x in range(1, 11)]
        self.assertEqual(quantile_type1(vals, 0.5), 5.0)
        self.assertEqual(quantile_type1(vals, 0.95), 10.0)
        self.assertEqual(quantile_type1(vals, 0.9), 9.0)


class TestNormalMethodKnownAnswer(unittest.TestCase):
    def test_exact_values(self):
        # demand [8,10,12,10,10]: mu=10, sample var=2
        # L=4 days, sigma_L=1 day, service 0.95
        # sigma_LT = sqrt(4*2 + 100*1) = sqrt(108) = 10.392304845413264
        # z = 1.6448536269514722
        # SS = z*sigma_LT = 17.093823878292794 ; ROP = 40 + SS -> 58 units
        cfg = Config(freq="daily", service_level=0.95, min_periods=1)
        r = compute_sku(series([8, 10, 12, 10, 10]), params(lt_mean=4, lt_std=1), cfg)
        self.assertEqual(r.method, "normal")
        self.assertEqual(r.cls.demand_class, "smooth")
        self.assertAlmostEqual(r.mean_d, 10.0)
        self.assertAlmostEqual(r.std_d, math.sqrt(2))
        self.assertAlmostEqual(r.z, 1.6448536269514722, places=12)
        self.assertAlmostEqual(r.safety_stock, 1.6448536269514722 * math.sqrt(108), places=9)
        self.assertAlmostEqual(r.safety_stock, 17.0938, places=3)
        self.assertAlmostEqual(r.rop, 40 + r.safety_stock, places=9)
        self.assertEqual(r.rop_units, 58)


class TestEmpiricalMethodKnownAnswer(unittest.TestCase):
    def test_exact_values(self):
        # values [0,0,5,0,0,0,9,0,1,0]: lumpy (ADI 3.33, CV^2 0.64)
        # L=3, sigma_L=0 -> window 3
        # window sums: [5,5,5,0,9,9,10,1]; sorted [0,1,5,5,5,9,9,10]
        # q(0.9) type-1: index ceil(0.9*8)-1 = 7 -> 10
        # mu = 1.5 ; SS = 10 - 1.5*3 = 5.5 ; ROP = 10
        cfg = Config(freq="daily", service_level=0.90, min_periods=1)
        r = compute_sku(series([0, 0, 5, 0, 0, 0, 9, 0, 1, 0]),
                        params(lt_mean=3, lt_std=0), cfg)
        self.assertEqual(r.method, "empirical")
        self.assertEqual(r.cls.demand_class, "lumpy")
        self.assertEqual(r.window, 3)
        self.assertEqual(r.quantile_value, 10.0)
        self.assertAlmostEqual(r.safety_stock, 5.5)
        self.assertAlmostEqual(r.rop, 10.0)
        self.assertEqual(r.rop_units, 10)

    def test_ss_never_negative(self):
        # A low quantile can fall below mu*L; SS must floor at 0.
        cfg = Config(freq="daily", service_level=0.51, min_periods=1)
        r = compute_sku(series([0, 0, 5, 0, 0, 0, 9, 0, 1, 0]),
                        params(lt_mean=3, lt_std=0), cfg)
        self.assertGreaterEqual(r.safety_stock, 0.0)


class TestZeroVariance(unittest.TestCase):
    """Guardrail 5."""

    def test_constant_demand_ss_zero_no_crash(self):
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series([5] * 40), params(lt_mean=6, lt_std=0), cfg)
        self.assertIn("CONSTANT_DEMAND", r.flags)
        self.assertEqual(r.safety_stock, 0.0)
        self.assertAlmostEqual(r.rop, 30.0)

    def test_constant_demand_uncertain_lead_time_keeps_lt_term(self):
        # SS = z * mu * sigma_L = 1.6448536269514722 * 5 * 2
        cfg = Config(freq="daily", service_level=0.95, min_periods=1)
        r = compute_sku(series([5] * 40), params(lt_mean=6, lt_std=2), cfg)
        self.assertIn("CONSTANT_DEMAND", r.flags)
        self.assertAlmostEqual(r.safety_stock, 1.6448536269514722 * 10, places=9)


class TestLowConfidence(unittest.TestCase):
    """Guardrail 6."""

    def test_short_history_withholds_recommendation(self):
        cfg = Config(freq="daily")  # default min 30
        r = compute_sku(series([4, 5, 6, 5, 4, 5, 6, 5, 4, 5]), params(on_hand=1), cfg)
        self.assertIn("LOW_CONFIDENCE", r.flags)
        self.assertIsNone(r.po_qty)  # no hard recommendation

    def test_enough_history_gives_recommendation(self):
        cfg = Config(freq="daily")
        r = compute_sku(series([5] * 30), params(on_hand=1), cfg)
        self.assertNotIn("LOW_CONFIDENCE", r.flags)
        self.assertIsNotNone(r.po_qty)


class TestLeadExceedsHistory(unittest.TestCase):
    """Guardrail 7."""

    def test_flagged_not_silent(self):
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series([0, 0, 5, 0, 0, 0, 9, 0, 1, 0]),
                        params(lt_mean=20, lt_std=0), cfg)
        self.assertIn("LEAD_GT_HISTORY", r.flags)
        # empirical windows are impossible; falls back to normal, flagged
        self.assertEqual(r.method, "normal")


class TestMethodLabels(unittest.TestCase):
    """Guardrail 8: method used is labeled per SKU."""

    def test_smooth_uses_normal(self):
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series([10, 12, 9, 11, 10, 12, 11, 10]), params(), cfg)
        self.assertEqual((r.cls.demand_class, r.method), ("smooth", "normal"))

    def test_intermittent_uses_empirical(self):
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series([0, 0, 5, 0, 0, 5, 0, 0, 5, 0]), params(lt_mean=3), cfg)
        self.assertEqual((r.cls.demand_class, r.method), ("intermittent", "empirical"))


class TestDefaultLtStdFlag(unittest.TestCase):
    """Guardrail 9 (flag propagation; the default itself is tested in test_loader)."""

    def test_flagged(self):
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series([5] * 10), params(defaulted=True), cfg)
        self.assertIn("DEFAULT_LT_STD", r.flags)


class TestPoSizing(unittest.TestCase):
    """Guardrail 11: case rounding, MOQ, cash-lockup."""

    CFG = Config(freq="daily", service_level=0.95, cover_days=30, min_periods=1)
    VALUES = [8, 10, 12, 10, 10]  # mu=10, SS=17.0938 (see normal known-answer)

    def test_case_rounding(self):
        # target = 300 + 17.0938 = 317.0938; position 50 -> raw 267.0938
        # ceil(267.0938/12)*12 = 276
        r = compute_sku(series(self.VALUES), params(case=12, on_hand=50), self.CFG)
        self.assertIn("REORDER_NOW", r.flags)
        self.assertEqual(r.po_qty, 276)
        self.assertNotIn("CASH_LOCKUP", r.flags)

    def test_moq_applied_and_case_aligned(self):
        # moq 300 -> ceil(300/12)*12 = 300 (already aligned); 300 < 1.5*267 -> no lockup
        r = compute_sku(series(self.VALUES), params(case=12, moq=300, on_hand=50), self.CFG)
        self.assertEqual(r.po_qty, 300)
        self.assertNotIn("CASH_LOCKUP", r.flags)

    def test_cash_lockup_flag(self):
        # moq 500 -> ceil(500/12)*12 = 504 > 1.5 * 267.09 = 400.6 -> lockup
        r = compute_sku(series(self.VALUES), params(case=12, moq=500, on_hand=50), self.CFG)
        self.assertEqual(r.po_qty, 504)
        self.assertIn("CASH_LOCKUP", r.flags)

    def test_no_order_above_rop(self):
        r = compute_sku(series(self.VALUES), params(on_hand=10000), self.CFG)
        self.assertEqual(r.po_qty, 0)
        self.assertNotIn("REORDER_NOW", r.flags)


class TestZeroRunFlag(unittest.TestCase):
    """Guardrail 12."""

    def test_flagged_at_threshold(self):
        vals = [5] * 10 + [0] * 7 + [5] * 10
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series(vals), params(), cfg)
        self.assertIn("ZERO_RUN", r.flags)

    def test_not_flagged_below_threshold(self):
        vals = [5] * 10 + [0] * 6 + [5] * 10
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series(vals), params(), cfg)
        self.assertNotIn("ZERO_RUN", r.flags)


class TestRecencyGuard(unittest.TestCase):
    """Guardrail 13."""

    def test_level_shift_flagged(self):
        vals = [10] * 32 + [20] * 28
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series(vals), params(), cfg)
        self.assertIn("RECENT_SHIFT", r.flags)

    def test_stable_series_not_flagged(self):
        vals = [10, 11, 9, 10] * 15  # stable around 10
        cfg = Config(freq="daily", min_periods=1)
        r = compute_sku(series(vals), params(), cfg)
        self.assertNotIn("RECENT_SHIFT", r.flags)


class TestWeeklyUnits(unittest.TestCase):
    def test_lead_time_converted_to_weekly_periods(self):
        # 14-day lead time on weekly data = 2 periods; mu 10/week
        # constant demand, sigma_L 0 -> ROP exactly 20
        cfg = Config(freq="weekly", min_periods=1)
        r = compute_sku(series([10] * 20, period_days=7),
                        params(lt_mean=14, lt_std=0, on_hand=100), cfg)
        self.assertAlmostEqual(r.lt_periods, 2.0)
        self.assertAlmostEqual(r.rop, 20.0)
        # days_left = position/mu * 7 = 100/10*7 = 70 days
        self.assertAlmostEqual(r.days_to_stockout, 70.0)


if __name__ == "__main__":
    unittest.main()
