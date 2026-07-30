"""Deterministic text rendering: report table, explain output, footer.

All floats use fixed format specs; all lists are sorted; output is
byte-identical across runs on the same inputs (guardrail 14).
"""
from __future__ import annotations

import math
from typing import List

from .calc import Config, SkuResult

CENSORED_CAVEAT = (
    "Sales history is CENSORED DEMAND: days you were out of stock record zero\n"
    "sales even though demand existed. Long zero runs (ZERO_RUN flag) may be\n"
    "stockouts. All estimates here are floors on true demand, not unbiased\n"
    "estimates. See README 'Limitations'."
)

FLAG_LEGEND = [
    ("REORDER_NOW", "inventory position is at or below the reorder point"),
    ("LOW_CONFIDENCE", "too little history for a hard recommendation (PO qty withheld)"),
    ("CONSTANT_DEMAND", "zero demand variance; safety stock covers lead-time risk only"),
    ("LEAD_GT_HISTORY", "lead time exceeds sales history; estimates are extrapolated"),
    ("DEFAULT_LT_STD", "lead_time_std missing; defaulted to 0.3 x lead_time_mean"),
    ("ZERO_RUN", "long run of zero-sales periods; possible stockout (censored demand)"),
    ("RECENT_SHIFT", "recent ~4 weeks deviate from the long-run mean; check trend/season"),
    ("CASH_LOCKUP", "MOQ/case-pack forces ordering far above target cover"),
    ("MOQ_ROUNDED", "MOQ was rounded up to a case-pack multiple"),
    ("NEG_CLIPPED(k)", "k rows had negative qty (returns); clipped to zero"),
    ("DUP_ROWS(k)", "k duplicate sku+date rows were summed"),
]

COLUMNS = [
    "sku", "class", "method", "n", "mean/prd", "std/prd", "adi", "cv2",
    "safety", "rop", "position", "days_left", "order_qty", "flags",
]


def _fmt_days(d: float) -> str:
    if math.isinf(d):
        return "inf"
    return f"{d:.1f}"


def result_row(r: SkuResult) -> List[str]:
    return [
        r.sku,
        r.cls.demand_class,
        r.method,
        str(r.n),
        f"{r.mean_d:.2f}",
        f"{r.std_d:.2f}",
        f"{r.cls.adi:.2f}",
        f"{r.cls.cv2:.2f}",
        f"{r.safety_stock:.1f}",
        str(r.rop_units),
        f"{r.position:g}",
        _fmt_days(r.days_to_stockout),
        "n/a" if r.po_qty is None else str(r.po_qty),
        ",".join(r.flags) if r.flags else "-",
    ]


def render_table(rows: List[List[str]], header: List[str]) -> str:
    widths = [len(h) for h in header]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    def line(cells):
        return "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()
    sep = "  ".join("-" * w for w in widths).rstrip()
    return "\n".join([line(header), sep] + [line(r) for r in rows])


def render_report(results: List[SkuResult], cfg: Config) -> str:
    ordered = sorted(results, key=lambda r: r.sort_key())
    rows = [result_row(r) for r in ordered]
    parts = [
        f"Reorder report  ({cfg.freq}, service level {cfg.service_level:g}, "
        f"target cover {cfg.cover_days:g} days)",
        "",
        render_table(rows, COLUMNS),
        "",
        "Flags:",
    ]
    used = {f.split("(")[0] for r in results for f in r.flags}
    for name, desc in FLAG_LEGEND:
        if name.split("(")[0] in used:
            parts.append(f"  {name:<16} {desc}")
    parts.append("")
    parts.append(CENSORED_CAVEAT)
    return "\n".join(parts) + "\n"


def render_explain(r: SkuResult, cfg: Config) -> str:
    """Print the full arithmetic for one SKU so the math is auditable."""
    p = r.params
    pd = cfg.period_days
    unit = "day" if pd == 1 else "week"
    L: List[str] = []
    a = L.append
    a(f"SKU {r.sku}")
    a("=" * (4 + len(r.sku)))
    a("")
    a("History")
    a(f"  active range        : {r.series.start.isoformat()} .. {r.series.end.isoformat()}"
      f"  ({r.n} {unit} periods; leading zero periods before first sale trimmed)")
    a(f"  demand mean  mu_d   : {r.mean_d:.4f} units/{unit}")
    a(f"  demand std   sd_d   : {r.std_d:.4f} units/{unit} (sample std, n-1)")
    a(f"  longest zero run    : {r.zero_run} periods")
    a("")
    a("Classification (Syntetos-Boylan)")
    nz = sum(1 for v in r.series.values if v > 0)
    a(f"  periods with demand : {nz} of {r.n}")
    a(f"  ADI  = {r.n} / {nz} = {r.cls.adi:.4f}   (cutoff 1.32)")
    a(f"  CV^2 = {r.cls.cv2:.4f}                (cutoff 0.49, on nonzero sizes)")
    a(f"  class               : {r.cls.demand_class}  ->  method: {r.method}")
    a("")
    a("Lead time")
    a(f"  lead_time_mean      : {p.lead_time_mean:g} days = {r.lt_periods:.4f} {unit} periods")
    std_src = "DEFAULTED to 0.3 x mean" if p.lt_std_defaulted else "from params file"
    a(f"  lead_time_std       : {p.lead_time_std:g} days = {r.lt_std_periods:.4f} periods ({std_src})")
    a("")
    a(f"Safety stock (service level {cfg.service_level:g})")
    if "CONSTANT_DEMAND" in r.flags:
        a("  demand variance is zero (CONSTANT_DEMAND):")
        a(f"  SS = z * mu_d * sigma_L = {r.z:.4f} * {r.mean_d:.4f} * {r.lt_std_periods:.4f}"
          f" = {r.safety_stock:.4f}")
    elif r.method == "empirical":
        a(f"  window w = ceil(L + sigma_L) = ceil({r.lt_periods:.4f} + {r.lt_std_periods:.4f})"
          f" = {r.window} periods")
        a(f"  computed {r.window_count} consecutive {r.window}-period demand sums")
        a(f"  Q = type-1 quantile of those sums at {cfg.service_level:g} = {r.quantile_value:.4f}")
        a(f"  SS = max(0, Q - mu_d * L) = max(0, {r.quantile_value:.4f} - "
          f"{r.mean_d:.4f} * {r.lt_periods:.4f}) = {r.safety_stock:.4f}")
    else:
        var_term = r.lt_periods * r.std_d**2
        lt_term = (r.mean_d**2) * (r.lt_std_periods**2)
        a(f"  z = NormalDist.inv_cdf({cfg.service_level:g}) = {r.z:.6f}")
        a(f"  sigma_LT = sqrt(L*sd_d^2 + mu_d^2*sigma_L^2)")
        a(f"           = sqrt({r.lt_periods:.4f}*{r.std_d:.4f}^2 + "
          f"{r.mean_d:.4f}^2*{r.lt_std_periods:.4f}^2)")
        a(f"           = sqrt({var_term:.4f} + {lt_term:.4f}) = {math.sqrt(var_term + lt_term):.4f}")
        a(f"  SS = z * sigma_LT = {r.safety_stock:.4f}")
    a("")
    a("Reorder point")
    a(f"  ROP = mu_d * L + SS = {r.mean_d:.4f} * {r.lt_periods:.4f} + {r.safety_stock:.4f}"
      f" = {r.rop:.4f}  ->  {r.rop_units} units (rounded up)")
    a("")
    a("Position and trigger")
    a(f"  position = on_hand + on_order = {p.on_hand:g} + {p.on_order:g} = {r.position:g}")
    a(f"  days until stockout ~= position / mu_d * {pd} = {_fmt_days(r.days_to_stockout)} days")
    trigger = "YES (position <= ROP)" if r.position <= r.rop_units else "no (position > ROP)"
    a(f"  reorder now?        : {trigger}")
    a("")
    a(f"Suggested PO (target cover {cfg.cover_days:g} days)")
    if r.po_qty is None:
        a(f"  n/a: only {r.n} periods of history (< {cfg.min_periods_eff}); LOW_CONFIDENCE —")
        a("  no hard recommendation rather than a confidently wrong number.")
    elif r.po_qty == 0:
        a("  0 (position is above the reorder point)")
    else:
        cover_p = cfg.cover_days / pd
        a(f"  target level = mu_d * cover + SS = {r.mean_d:.4f} * {cover_p:.4f} + "
          f"{r.safety_stock:.4f} = {r.target_level:.4f}")
        a(f"  raw = max(target - position, case_pack) = max({r.target_level:.4f} - {r.position:g}, "
          f"{p.case_pack}) = {r.raw_order:.4f}")
        a(f"  rounded up to case_pack {p.case_pack} and MOQ {p.moq}  ->  {r.po_qty} units")
        if "CASH_LOCKUP" in r.flags:
            a(f"  CASH_LOCKUP: {r.po_qty} is more than 1.5x the raw need of {r.raw_order:.1f};")
            a("  MOQ/case-pack is locking up cash beyond your target cover.")
    if r.flags:
        a("")
        a(f"Flags: {', '.join(r.flags)}")
    a("")
    a(CENSORED_CAVEAT)
    return "\n".join(L) + "\n"
