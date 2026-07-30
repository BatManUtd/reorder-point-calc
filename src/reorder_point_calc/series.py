"""Turn aggregated (sku, date) -> qty data into regular demand series.

Responsibilities:
- enforce the declared frequency (--daily / --weekly), never infer silently
- zero-fill gaps inside each SKU's active range
- trim leading zeros: days before the first sale are 'not yet stocked',
  not 'zero demand'
"""
from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .loader import Problem, SalesData


@dataclass
class DemandSeries:
    sku: str
    start: datetime.date
    end: datetime.date  # start date of the last period
    period_days: int  # 1 (daily) or 7 (weekly)
    values: List[float] = field(default_factory=list)
    dup_rows: int = 0
    neg_clipped: int = 0

    @property
    def n(self) -> int:
        return len(self.values)


def _weekly_end(start: datetime.date, global_end: datetime.date) -> datetime.date:
    """Last weekly period start on or before global_end, aligned to `start`."""
    span = (global_end - start).days
    return start + datetime.timedelta(days=7 * (span // 7))


def build_series(
    sales: SalesData, freq: str, sales_path: str
) -> Tuple[Dict[str, DemandSeries], List[Problem], List[str]]:
    """Build per-SKU zero-filled demand series.

    Returns (series_by_sku, problems, notes). Any problem means the file
    does not match the declared frequency and no math should run.
    """
    assert freq in ("daily", "weekly")
    period_days = 1 if freq == "daily" else 7
    problems: List[Problem] = []
    notes: List[str] = []
    out: Dict[str, DemandSeries] = {}
    if not sales.by_sku:
        return out, problems, notes

    global_end = max(max(dates) for dates in sales.by_sku.values())

    # --- frequency plausibility / consistency checks (guardrail 2) ---
    all_gaps: List[int] = []
    for sku in sorted(sales.by_sku):
        dates = sorted(sales.by_sku[sku])
        gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
        all_gaps.extend(gaps)
        if freq == "weekly":
            bad = [g for g in gaps if g % 7 != 0]
            if bad:
                problems.append(
                    Problem(
                        sales_path,
                        0,
                        f"sku '{sku}': dates are not on a regular weekly grid "
                        f"(found gaps of {sorted(set(bad))} days between observations). "
                        "Weekly data must use one date per week, always the same weekday. "
                        "If this is daily data, rerun with --daily.",
                    )
                )
    if freq == "daily" and len(all_gaps) >= 3:
        if all(g >= 7 and g % 7 == 0 for g in all_gaps):
            problems.append(
                Problem(
                    sales_path,
                    0,
                    "--daily was given but every gap between observations is a "
                    "multiple of 7 days; this file looks like weekly data. "
                    "Rerun with --weekly (frequency is never silently inferred).",
                )
            )
    if problems:
        return out, problems, notes

    for sku in sorted(sales.by_sku):
        day_qty = sales.by_sku[sku]
        # Trim leading zeros (guardrail 3): the active range starts at the
        # first date with a positive sale. Anything earlier is
        # 'not yet stocked', not zero demand.
        sale_dates = sorted(d for d, q in day_qty.items() if q > 0)
        if not sale_dates:
            notes.append(
                f"WARNING: sku '{sku}' has rows but no positive sales; "
                "skipped (cannot estimate demand from all-zero history)."
            )
            continue
        start = sale_dates[0]
        end = global_end if freq == "daily" else _weekly_end(start, global_end)
        values: List[float] = []
        d = start
        while d <= end:
            values.append(float(day_qty.get(d, 0.0)))
            d += datetime.timedelta(days=period_days)
        out[sku] = DemandSeries(
            sku=sku,
            start=start,
            end=end,
            period_days=period_days,
            values=values,
            dup_rows=sales.dup_rows.get(sku, 0),
            neg_clipped=sales.neg_clipped.get(sku, 0),
        )
    return out, problems, notes


def longest_zero_run(values: List[float]) -> int:
    """Longest run of consecutive zero periods (censored-demand signal)."""
    best = run = 0
    for v in values:
        run = run + 1 if v == 0 else 0
        best = max(best, run)
    return best
