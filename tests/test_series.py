"""Guardrails 2 (frequency), 3 (dups/zero-fill/leading-zero trim)."""
import datetime
import unittest

import context  # noqa: F401

from reorder_point_calc.loader import SalesData
from reorder_point_calc.series import build_series, longest_zero_run

D = datetime.date


def sales(by_sku, dup=None, neg=None):
    return SalesData(by_sku=by_sku, dup_rows=dup or {}, neg_clipped=neg or {})


class TestZeroFillAndTrim(unittest.TestCase):
    def test_gaps_zero_filled(self):
        data = sales({"A": {D(2026, 1, 1): 5.0, D(2026, 1, 4): 3.0}})
        series, problems, _ = build_series(data, "daily", "s.csv")
        self.assertEqual(problems, [])
        self.assertEqual(series["A"].values, [5.0, 0.0, 0.0, 3.0])

    def test_leading_zeros_trimmed(self):
        # Rows exist from Jan 1 but first SALE is Jan 3: the SKU was not
        # yet stocked before that, so the series must start at Jan 3.
        data = sales({"A": {D(2026, 1, 1): 0.0, D(2026, 1, 2): 0.0,
                            D(2026, 1, 3): 4.0, D(2026, 1, 5): 2.0}})
        series, problems, _ = build_series(data, "daily", "s.csv")
        self.assertEqual(problems, [])
        self.assertEqual(series["A"].start, D(2026, 1, 3))
        self.assertEqual(series["A"].values, [4.0, 0.0, 2.0])

    def test_trailing_zeros_kept_via_global_end(self):
        # B stopped selling but the file runs to Jan 6 (via A): trailing
        # zeros are real zero-demand periods and must be kept.
        data = sales({
            "A": {D(2026, 1, 6): 1.0},
            "B": {D(2026, 1, 1): 9.0},
        })
        series, problems, _ = build_series(data, "daily", "s.csv")
        self.assertEqual(series["B"].values, [9.0, 0.0, 0.0, 0.0, 0.0, 0.0])

    def test_all_zero_sku_skipped_with_warning(self):
        data = sales({"A": {D(2026, 1, 1): 0.0}, "B": {D(2026, 1, 1): 2.0}})
        series, problems, notes = build_series(data, "daily", "s.csv")
        self.assertNotIn("A", series)
        self.assertTrue(any("no positive sales" in n for n in notes))

    def test_dup_and_neg_counts_carried(self):
        data = sales({"A": {D(2026, 1, 1): 5.0}}, dup={"A": 2}, neg={"A": 1})
        series, _, _ = build_series(data, "daily", "s.csv")
        self.assertEqual(series["A"].dup_rows, 2)
        self.assertEqual(series["A"].neg_clipped, 1)


class TestFrequency(unittest.TestCase):
    def test_daily_data_that_looks_weekly_errors(self):
        days = {D(2026, 1, 1) + datetime.timedelta(days=7 * i): 5.0 for i in range(6)}
        data = sales({"A": days})
        _, problems, _ = build_series(data, "daily", "s.csv")
        self.assertTrue(any("looks like weekly" in p.message for p in problems))

    def test_weekly_with_irregular_dates_errors(self):
        data = sales({"A": {D(2026, 1, 5): 5.0, D(2026, 1, 12): 3.0, D(2026, 1, 15): 2.0}})
        _, problems, _ = build_series(data, "weekly", "s.csv")
        self.assertTrue(any("weekly grid" in p.message for p in problems))

    def test_weekly_regular_ok_and_gap_filled(self):
        data = sales({"A": {D(2026, 1, 5): 5.0, D(2026, 1, 19): 3.0}})
        series, problems, _ = build_series(data, "weekly", "s.csv")
        self.assertEqual(problems, [])
        self.assertEqual(series["A"].values, [5.0, 0.0, 3.0])
        self.assertEqual(series["A"].period_days, 7)


class TestZeroRun(unittest.TestCase):
    def test_longest_run(self):
        self.assertEqual(longest_zero_run([1, 0, 0, 0, 2, 0]), 3)
        self.assertEqual(longest_zero_run([1, 2]), 0)
        self.assertEqual(longest_zero_run([]), 0)


if __name__ == "__main__":
    unittest.main()
