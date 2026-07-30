"""Guardrail 1 (schema validation, encodings), 9 (lt_std default), parts of 4/11."""
import os
import tempfile
import unittest

import context  # noqa: F401  (sys.path setup)

from reorder_point_calc.loader import (
    detect_date_format,
    load_params,
    load_sales,
    parse_number,
)


def write_tmp(content, encoding="utf-8", binary=False):
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "wb") as fh:
        fh.write(content if binary else content.encode(encoding))
    return path


class TestParseNumber(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_number("12")[0], 12.0)
        self.assertEqual(parse_number(" -3.5 ")[0], -3.5)
        self.assertEqual(parse_number("+7")[0], 7.0)

    def test_currency_rejected(self):
        for bad in ("$12", "£4.50", "12 units", "EUR 5"):
            val, err = parse_number(bad)
            self.assertIsNone(val, bad)
            self.assertIn("not numeric", err)

    def test_nan_blank_rejected(self):
        self.assertIn("blank", parse_number("")[1])
        self.assertIn("blank", parse_number("   ")[1])
        for bad in ("NaN", "nan", "inf", "null", "N/A"):
            val, err = parse_number(bad)
            self.assertIsNone(val, bad)

    def test_thousands_separator_rejected(self):
        val, err = parse_number("1,234")
        self.assertIsNone(val)
        self.assertIn("comma", err)


class TestSalesLoading(unittest.TestCase):
    def test_missing_column_named(self):
        path = write_tmp("sku,when,qty\nA,2026-01-01,5\n")
        try:
            _, problems = load_sales(path)
            msgs = [str(p) for p in problems]
            self.assertTrue(any("missing required column 'date'" in m for m in msgs))
        finally:
            os.unlink(path)

    def test_row_numbered_errors(self):
        path = write_tmp("sku,date,qty\nA,2026-01-01,5\nA,2026-01-02,$9\nA,2026-01-03,\n")
        try:
            _, problems = load_sales(path)
            rows = sorted(p.row for p in problems)
            self.assertEqual(rows, [3, 4])
        finally:
            os.unlink(path)

    def test_utf8_bom_handled(self):
        path = write_tmp(b"\xef\xbb\xbfsku,date,qty\nA,2026-01-01,5\n", binary=True)
        try:
            data, problems = load_sales(path)
            self.assertEqual(problems, [])
            self.assertIn("A", data.by_sku)
        finally:
            os.unlink(path)

    def test_cp1252_fallback_noted(self):
        # 0xE9 = e-acute in cp1252, invalid as UTF-8 lead byte sequence here
        path = write_tmp(b"sku,date,qty\nCAF\xc9-1,2026-01-01,5\n", binary=True)
        try:
            data, problems = load_sales(path)
            self.assertEqual(problems, [])
            self.assertTrue(any("not valid UTF-8" in n for n in data.notes))
        finally:
            os.unlink(path)

    def test_negative_clipped_and_counted(self):
        path = write_tmp("sku,date,qty\nA,2026-01-01,5\nA,2026-01-02,-3\nA,2026-01-03,-1\n")
        try:
            data, problems = load_sales(path)
            self.assertEqual(problems, [])
            self.assertEqual(data.neg_clipped["A"], 2)
            # clipped to zero, never negative
            self.assertTrue(all(v >= 0 for v in data.by_sku["A"].values()))
        finally:
            os.unlink(path)

    def test_orderline_mode_detected(self):
        path = write_tmp(
            "order_id,sku,date,qty\n1,A,2026-01-01,2\n2,A,2026-01-01,3\n"
        )
        try:
            data, problems = load_sales(path)
            self.assertEqual(problems, [])
            self.assertEqual(data.mode, "orderline")
            import datetime
            self.assertEqual(data.by_sku["A"][datetime.date(2026, 1, 1)], 5.0)
            self.assertEqual(data.dup_rows, {})  # no dup warning for order lines
        finally:
            os.unlink(path)

    def test_aggregated_duplicates_summed_and_warned(self):
        path = write_tmp("sku,date,qty\nA,2026-01-01,2\nA,2026-01-01,3\n")
        try:
            data, problems = load_sales(path)
            self.assertEqual(problems, [])
            import datetime
            self.assertEqual(data.by_sku["A"][datetime.date(2026, 1, 1)], 5.0)
            self.assertEqual(data.dup_rows["A"], 1)
        finally:
            os.unlink(path)


class TestDateDetection(unittest.TestCase):
    def test_iso_silent(self):
        fmt, problems, note = detect_date_format({"2026-01-31": 2}, "f.csv", None)
        self.assertEqual(fmt, "%Y-%m-%d")
        self.assertEqual(problems, [])
        self.assertIsNone(note)

    def test_unambiguous_mdy_detected_with_note(self):
        fmt, problems, note = detect_date_format(
            {"01/31/2026": 2, "02/01/2026": 3}, "f.csv", None
        )
        self.assertEqual(fmt, "%m/%d/%Y")
        self.assertEqual(problems, [])
        self.assertIn("MM/DD/YYYY", note)

    def test_ambiguous_reported(self):
        fmt, problems, _ = detect_date_format({"01/02/2026": 2}, "f.csv", None)
        self.assertIsNone(fmt)
        self.assertTrue(any("ambiguous" in p.message for p in problems))

    def test_forced_format(self):
        fmt, problems, _ = detect_date_format({"01/02/2026": 2}, "f.csv", "%d/%m/%Y")
        self.assertEqual(fmt, "%d/%m/%Y")
        self.assertEqual(problems, [])

    def test_mixed_formats_row_numbered(self):
        fmt, problems, _ = detect_date_format(
            {"2026-01-01": 2, "2026-01-02": 3, "06/15/2026": 7}, "f.csv", None
        )
        self.assertIsNone(fmt)
        self.assertEqual([p.row for p in problems], [7])


class TestParamsLoading(unittest.TestCase):
    HEADER = "sku,lead_time_mean,lead_time_std,moq,case_pack,on_hand,on_order\n"

    def test_missing_lt_std_defaults_with_warning(self):
        path = write_tmp(self.HEADER + "A,10,,0,1,5,0\n")
        try:
            params, problems, notes = load_params(path)
            self.assertEqual(problems, [])
            self.assertAlmostEqual(params["A"].lead_time_std, 3.0)
            self.assertTrue(params["A"].lt_std_defaulted)
            self.assertTrue(any("0.3 x lead_time_mean" in n for n in notes))
        finally:
            os.unlink(path)

    def test_moq_case_sanity(self):
        # fractional moq rejected; negative case rejected; moq rounded to case
        path = write_tmp(
            self.HEADER + "A,10,2,2.5,6,5,0\nB,10,2,10,0,5,0\nC,10,2,50,12,5,0\n"
        )
        try:
            params, problems, notes = load_params(path)
            msgs = " | ".join(p.message for p in problems)
            self.assertIn("moq '2.5' must be a whole number", msgs)
            self.assertIn("case_pack", msgs)
            self.assertEqual(params["C"].moq, 60)  # rounded up to case multiple
            self.assertTrue(params["C"].moq_rounded_to_case)
            self.assertTrue(any("not a multiple of" in n for n in notes))
        finally:
            os.unlink(path)

    def test_duplicate_sku_rejected(self):
        path = write_tmp(self.HEADER + "A,10,2,0,1,5,0\nA,10,2,0,1,5,0\n")
        try:
            _, problems, _ = load_params(path)
            self.assertTrue(any("duplicate" in p.message for p in problems))
            self.assertEqual(problems[0].row, 3)
        finally:
            os.unlink(path)

    def test_negative_lead_time_rejected(self):
        path = write_tmp(self.HEADER + "A,-5,2,0,1,5,0\n")
        try:
            _, problems, _ = load_params(path)
            self.assertTrue(any("lead_time_mean" in p.message for p in problems))
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
