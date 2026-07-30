"""End-to-end CLI tests: exit codes, determinism, guardrails 2, 10, 12, 14."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import context

from reorder_point_calc import cli

ROOT = context.PROJECT_ROOT
CLEAN_SALES = os.path.join(context.EXAMPLES, "clean_sales.csv")
CLEAN_ORDERS = os.path.join(context.EXAMPLES, "clean_orders.csv")
CLEAN_PARAMS = os.path.join(context.EXAMPLES, "clean_params.csv")
MESSY_SALES = os.path.join(context.EXAMPLES, "messy_sales.csv")
MESSY_PARAMS = os.path.join(context.EXAMPLES, "messy_params.csv")


def run_cli(*args):
    env = dict(os.environ, PYTHONPATH=context.SRC)
    return subprocess.run(
        [sys.executable, "-m", "reorder_point_calc", *args],
        capture_output=True, text=True, env=env, cwd=ROOT, timeout=120,
    )


class TestExitCodes(unittest.TestCase):
    """Guardrail 14: 0 ok, 1 validation, 2 crash."""

    def test_ok_is_zero(self):
        p = run_cli("validate", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--daily")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("OK", p.stdout)

    def test_validation_errors_are_one(self):
        p = run_cli("validate", "--sales", MESSY_SALES, "--params", MESSY_PARAMS, "--daily")
        self.assertEqual(p.returncode, 1)
        self.assertIn("row 4", p.stderr)  # row-numbered errors
        self.assertIn("currency", p.stderr)

    def test_missing_file_is_one(self):
        p = run_cli("validate", "--sales", "no_such.csv", "--params", CLEAN_PARAMS, "--daily")
        self.assertEqual(p.returncode, 1)

    def test_crash_is_two(self):
        with mock.patch.dict(cli.COMMANDS, {"validate": mock.Mock(side_effect=RuntimeError("boom"))}):
            code = cli.main(["validate", "--sales", CLEAN_SALES,
                             "--params", CLEAN_PARAMS, "--daily"])
        self.assertEqual(code, 2)


class TestFrequencyFlag(unittest.TestCase):
    """Guardrail 2: explicit --daily/--weekly, never inferred."""

    def test_frequency_flag_required(self):
        p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS)
        self.assertEqual(p.returncode, 1)
        self.assertIn("--daily", p.stderr)

    def test_daily_data_with_weekly_flag_errors(self):
        p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--weekly")
        self.assertEqual(p.returncode, 1)
        self.assertIn("weekly grid", p.stderr)


class TestServiceLevel(unittest.TestCase):
    """Guardrail 10."""

    def test_one_hundred_percent_rejected(self):
        p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS,
                    "--daily", "--service-level", "1.0")
        self.assertEqual(p.returncode, 1)
        self.assertIn("infinite", p.stderr)

    def test_half_rejected(self):
        p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS,
                    "--daily", "--service-level", "0.5")
        self.assertEqual(p.returncode, 1)


class TestReport(unittest.TestCase):
    def test_deterministic_output(self):
        """Guardrail 14: two runs are byte-identical."""
        a = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--daily")
        b = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--daily")
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(a.stdout, b.stdout)
        self.assertEqual(a.stderr, b.stderr)

    def test_sorted_by_days_until_stockout(self):
        p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--daily")
        lines = [l for l in p.stdout.splitlines() if l and not l.startswith(("Reorder", "Flags",
                 " ", "-", "sku", "Sales"))]
        days = []
        for line in lines:
            cells = line.split()
            if len(cells) >= 13:
                days.append(float("inf") if cells[11] == "inf" else float(cells[11]))
        self.assertGreaterEqual(len(days), 5)
        self.assertEqual(days, sorted(days))

    def test_censored_demand_caveat_in_footer(self):
        """Guardrail 12: report footer documents sales-is-not-demand."""
        p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--daily")
        self.assertIn("CENSORED DEMAND", p.stdout)

    def test_orderline_and_aggregated_agree(self):
        """The order-line export aggregates to the same demand series."""
        a = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--daily")
        b = run_cli("report", "--sales", CLEAN_ORDERS, "--params", CLEAN_PARAMS, "--daily")
        self.assertEqual(a.stdout, b.stdout)

    def test_output_file_written(self):
        fd, path = tempfile.mkstemp(suffix=".txt")
        os.close(fd)
        try:
            p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS,
                        "--daily", "--output", path)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, "")  # table went to the file, not stdout
            with open(path, encoding="utf-8") as fh:
                self.assertIn("CENSORED DEMAND", fh.read())
        finally:
            os.unlink(path)

    def test_lt_std_default_warning_visible(self):
        """Guardrail 9: the 0.3 x mean default is loudly reported."""
        p = run_cli("report", "--sales", CLEAN_SALES, "--params", CLEAN_PARAMS, "--daily")
        self.assertIn("0.3 x lead_time_mean", p.stderr)
        self.assertIn("DEFAULT_LT_STD", p.stdout)


class TestExplain(unittest.TestCase):
    def test_shows_arithmetic(self):
        p = run_cli("explain", "GIZMO-MINI", "--sales", CLEAN_SALES,
                    "--params", CLEAN_PARAMS, "--daily")
        self.assertEqual(p.returncode, 0, p.stderr)
        for needle in ("ADI", "CV^2", "Safety stock", "Reorder point", "quantile"):
            self.assertIn(needle, p.stdout)

    def test_unknown_sku_is_validation_error(self):
        p = run_cli("explain", "NOPE", "--sales", CLEAN_SALES,
                    "--params", CLEAN_PARAMS, "--daily")
        self.assertEqual(p.returncode, 1)
        self.assertIn("not found", p.stderr)


if __name__ == "__main__":
    unittest.main()
