"""Command-line interface.

Commands:
  validate  check input files; report every problem with row numbers
  report    per-SKU reorder table, sorted by days-until-stockout
  explain   full arithmetic for one SKU

Exit codes: 0 = ok, 1 = validation errors (or usage errors), 2 = crash.
"""
from __future__ import annotations

import argparse
import sys
from typing import List, Optional, Tuple

from . import __version__
from .calc import Config, SkuResult, check_service_level, compute_sku
from .loader import Problem, load_params, load_sales
from .output import render_explain, render_report
from .series import build_series

EXIT_OK = 0
EXIT_VALIDATION = 1
EXIT_CRASH = 2


class UsageError(Exception):
    """Bad arguments or invalid option values (exit code 1)."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # route argparse errors through exit code 1
        raise UsageError(f"{self.prog}: error: {message}")


def _common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--sales", required=True, help="sales history CSV (aggregated or order-line)")
    p.add_argument("--params", required=True, help="per-SKU parameters CSV")
    freq = p.add_mutually_exclusive_group(required=True)
    freq.add_argument("--daily", action="store_const", dest="freq", const="daily",
                      help="sales file has one row per SKU per day")
    freq.add_argument("--weekly", action="store_const", dest="freq", const="weekly",
                      help="sales file has one row per SKU per week (same weekday)")
    p.add_argument("--date-format", default=None,
                   help="explicit strptime date format (e.g. %%m/%%d/%%Y); default: ISO or auto-detect")


def _report_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--service-level", type=float, default=0.95,
                   help="cycle service level in (0.50, 0.9999] (default 0.95)")
    p.add_argument("--cover-days", type=float, default=30.0,
                   help="target days of cover for PO sizing (default 30)")
    p.add_argument("--min-periods", type=int, default=None,
                   help="min periods of history before a hard recommendation "
                        "(default 30 daily / 12 weekly)")
    p.add_argument("--recency-sigma", type=float, default=2.0,
                   help="flag RECENT_SHIFT when the trailing ~4 weeks deviate more than "
                        "this many sigma from the full-window mean (default 2.0)")
    p.add_argument("--zero-run", type=int, default=None,
                   help="flag ZERO_RUN at this many consecutive zero periods "
                        "(default 7 daily / 3 weekly)")


def build_parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="reorder_point_calc",
                 description="Deterministic reorder-point / safety-stock calculator "
                             "from a sales-history CSV. Stdlib only; no network.")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    pv = sub.add_parser("validate", help="check input files; report every problem with row numbers")
    _common_args(pv)

    pr = sub.add_parser("report", help="per-SKU reorder table sorted by days-until-stockout")
    _common_args(pr)
    _report_args(pr)
    pr.add_argument("--output", default=None,
                    help="write the report to this file instead of stdout "
                         "(nothing else is ever written)")

    pe = sub.add_parser("explain", help="print the full arithmetic for one SKU")
    pe.add_argument("sku", help="SKU to explain")
    _common_args(pe)
    _report_args(pe)
    return ap


def _load_everything(args) -> Tuple[dict, dict, List[Problem], List[str]]:
    """Load sales + params, build series. Returns (series, params, problems, notes)."""
    sales, sales_problems = load_sales(args.sales, args.date_format)
    params, param_problems, param_notes = load_params(args.params)
    problems = list(sales_problems) + list(param_problems)
    notes = list(sales.notes) + list(param_notes)
    series = {}
    if not sales_problems:
        series, freq_problems, series_notes = build_series(sales, args.freq, args.sales)
        problems.extend(freq_problems)
        notes.extend(series_notes)
    # Cross-checks (warnings, not errors: stray SKUs are normal in exports).
    if not problems:
        only_sales = sorted(set(series) - set(params))
        only_params = sorted(set(params) - set(series))
        for sku in only_sales:
            notes.append(f"WARNING: sku '{sku}' has sales but no params row; skipped.")
        for sku in only_params:
            notes.append(f"WARNING: sku '{sku}' has params but no sales history; skipped.")
    return series, params, problems, notes


def _emit(notes: List[str], problems: List[Problem]) -> None:
    for note in notes:
        print(note, file=sys.stderr)
    for prob in sorted(problems, key=lambda p: (p.file, p.row, p.message)):
        print(f"ERROR: {prob}", file=sys.stderr)


def _make_config(args) -> Config:
    err = check_service_level(args.service_level)
    if err:
        raise UsageError(err)
    if args.cover_days <= 0:
        raise UsageError(f"--cover-days must be > 0 (got {args.cover_days:g})")
    if args.min_periods is not None and args.min_periods < 1:
        raise UsageError("--min-periods must be >= 1")
    if args.recency_sigma <= 0:
        raise UsageError("--recency-sigma must be > 0")
    if args.zero_run is not None and args.zero_run < 1:
        raise UsageError("--zero-run must be >= 1")
    return Config(
        freq=args.freq,
        service_level=args.service_level,
        cover_days=args.cover_days,
        min_periods=args.min_periods,
        recency_sigma=args.recency_sigma,
        zero_run_threshold=args.zero_run,
    )


def cmd_validate(args) -> int:
    series, params, problems, notes = _load_everything(args)
    for sku in sorted(series):
        s = series[sku]
        if s.dup_rows:
            notes.append(f"WARNING: sku '{sku}': {s.dup_rows} duplicate sku+date row(s) summed.")
        if s.neg_clipped:
            notes.append(f"WARNING: sku '{sku}': {s.neg_clipped} negative qty row(s) "
                         "(returns/adjustments) clipped to zero.")
    _emit(notes, problems)
    if problems:
        print(f"FAIL: {len(problems)} problem(s) found. Fix them and rerun.", file=sys.stderr)
        return EXIT_VALIDATION
    usable = sorted(set(series) & set(params))
    print(f"OK: inputs are valid. {len(usable)} SKU(s) ready "
          f"({len(series)} in sales, {len(params)} in params).")
    return EXIT_OK


def _compute_all(args) -> Tuple[List[SkuResult], Config, List[Problem], List[str]]:
    cfg = _make_config(args)
    series, params, problems, notes = _load_everything(args)
    results: List[SkuResult] = []
    if not problems:
        for sku in sorted(set(series) & set(params)):
            results.append(compute_sku(series[sku], params[sku], cfg))
    return results, cfg, problems, notes


def cmd_report(args) -> int:
    results, cfg, problems, notes = _compute_all(args)
    _emit(notes, problems)
    if problems:
        return EXIT_VALIDATION
    if not results:
        print("ERROR: no SKUs present in both the sales and params files.", file=sys.stderr)
        return EXIT_VALIDATION
    text = render_report(results, cfg)
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(f"Report written to {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return EXIT_OK


def cmd_explain(args) -> int:
    results, cfg, problems, notes = _compute_all(args)
    _emit(notes, problems)
    if problems:
        return EXIT_VALIDATION
    match = [r for r in results if r.sku == args.sku]
    if not match:
        known = ", ".join(sorted(r.sku for r in results)) or "none"
        print(f"ERROR: sku '{args.sku}' not found in both inputs. Known SKUs: {known}",
              file=sys.stderr)
        return EXIT_VALIDATION
    sys.stdout.write(render_explain(match[0], cfg))
    return EXIT_OK


COMMANDS = {"validate": cmd_validate, "report": cmd_report, "explain": cmd_explain}


def main(argv: Optional[List[str]] = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        return COMMANDS[args.command](args)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_VALIDATION
    except SystemExit as exc:  # argparse --version/--help
        code = exc.code if isinstance(exc.code, int) else 0
        return code
    except KeyboardInterrupt:
        print("ERROR: interrupted", file=sys.stderr)
        return EXIT_CRASH
    except Exception as exc:  # noqa: BLE001 - guardrail 14: crash => exit 2
        print(f"ERROR (crash): {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_CRASH
