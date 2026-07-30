"""Safety stock, reorder point and PO sizing.

Two safety-stock methods, chosen by demand class:

normal (smooth SKUs only):
    sigma_LT = sqrt(L * sigma_d^2 + mu_d^2 * sigma_L^2)
    SS  = z * sigma_LT
    ROP = mu_d * L + SS
  where L and sigma_L are the lead time in PERIODS, mu_d/sigma_d the
  per-period demand mean/std, z the standard-normal quantile of the
  service level.

empirical (intermittent / lumpy SKUs):
    w = ceil(L + sigma_L)                      (one-sigma lead-time padding)
    window sums = all consecutive w-period sums of the history
    Q  = type-1 quantile of the window sums at the service level
    SS  = max(0, Q - mu_d * L)
    ROP = mu_d * L + SS = max(Q, mu_d * L)
  No distributional assumption: the history itself is the distribution.

PO sizing (EOQ deliberately cut - its cost inputs are unknowable here):
    target level = mu_d * cover_periods + SS
    raw = target level - inventory position       (when position <= ROP)
    qty = ceil(raw / case_pack) * case_pack, then raised to MOQ
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import List, Optional

from .classify import Classification, classify
from .loader import SkuParams
from .series import DemandSeries, longest_zero_run

# Canonical flag order (deterministic output).
FLAG_ORDER = [
    "REORDER_NOW",
    "LOW_CONFIDENCE",
    "CONSTANT_DEMAND",
    "LEAD_GT_HISTORY",
    "DEFAULT_LT_STD",
    "ZERO_RUN",
    "RECENT_SHIFT",
    "CASH_LOCKUP",
    "MOQ_ROUNDED",
    "NEG_CLIPPED",
    "DUP_ROWS",
]


@dataclass
class Config:
    freq: str = "daily"  # daily | weekly
    service_level: float = 0.95
    cover_days: float = 30.0
    min_periods: Optional[int] = None  # default depends on freq
    recency_sigma: float = 2.0
    zero_run_threshold: Optional[int] = None  # periods; default depends on freq

    @property
    def period_days(self) -> int:
        return 1 if self.freq == "daily" else 7

    @property
    def min_periods_eff(self) -> int:
        if self.min_periods is not None:
            return self.min_periods
        return 30 if self.freq == "daily" else 12

    @property
    def zero_run_eff(self) -> int:
        if self.zero_run_threshold is not None:
            return self.zero_run_threshold
        return 7 if self.freq == "daily" else 3

    @property
    def recency_window(self) -> int:
        """Trailing window (periods) ~= 4 weeks."""
        return 28 if self.freq == "daily" else 4


def check_service_level(s: float) -> Optional[str]:
    """Guardrail 10: service level must be in (0.50, 0.9999]."""
    if s >= 1.0:
        return (
            f"service level {s:g} is impossible: a 100% service level requires "
            "infinite safety stock (the normal quantile diverges as the target "
            "approaches 1). Pick something achievable, e.g. 0.95 or 0.98."
        )
    if s > 0.9999:
        return f"service level {s:g} is above the supported maximum of 0.9999."
    if s <= 0.50:
        return (
            f"service level {s:g} is at or below 0.50, which means holding zero "
            "or negative safety stock; that is not a service target. Use a value "
            "in (0.50, 0.9999]."
        )
    return None


def quantile_type1(values: List[float], q: float) -> float:
    """Deterministic type-1 (inverse ECDF) quantile. Slightly conservative."""
    if not values:
        raise ValueError("quantile of empty list")
    s = sorted(values)
    idx = max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))
    return s[idx]


@dataclass
class SkuResult:
    sku: str
    series: DemandSeries
    params: SkuParams
    cls: Classification
    method: str  # normal | empirical
    n: int
    mean_d: float
    std_d: float
    lt_periods: float
    lt_std_periods: float
    z: float
    safety_stock: float
    rop: float  # float; ceil for display
    position: float
    days_to_stockout: float  # math.inf if mean demand is 0
    po_qty: Optional[int]  # None => no hard recommendation (LOW_CONFIDENCE)
    target_level: float
    raw_order: float
    flags: List[str] = field(default_factory=list)
    # extras for `explain`
    window: int = 0
    window_count: int = 0
    quantile_value: float = 0.0
    recent_mean: Optional[float] = None
    recent_threshold: Optional[float] = None
    zero_run: int = 0

    @property
    def rop_units(self) -> int:
        return math.ceil(round(self.rop, 9))

    def sort_key(self):
        return (self.days_to_stockout, self.sku)


def _flags_sorted(flags: List[str]) -> List[str]:
    order = {f: i for i, f in enumerate(FLAG_ORDER)}
    return sorted(set(flags), key=lambda f: (order.get(f.split("(")[0], 99), f))


def compute_sku(series: DemandSeries, params: SkuParams, cfg: Config) -> SkuResult:
    """All the math for one SKU. Deterministic; no randomness anywhere."""
    values = series.values
    n = len(values)
    mean_d = statistics.fmean(values)
    std_d = statistics.stdev(values) if n >= 2 else 0.0
    cls = classify(values)

    period_days = cfg.period_days
    lt_periods = params.lead_time_mean / period_days
    lt_std_periods = params.lead_time_std / period_days
    z = statistics.NormalDist().inv_cdf(cfg.service_level)

    flags: List[str] = []
    if params.lt_std_defaulted:
        flags.append("DEFAULT_LT_STD")
    if params.moq_rounded_to_case:
        flags.append("MOQ_ROUNDED")
    if series.neg_clipped:
        flags.append(f"NEG_CLIPPED({series.neg_clipped})")
    if series.dup_rows:
        flags.append(f"DUP_ROWS({series.dup_rows})")

    low_confidence = n < cfg.min_periods_eff
    if low_confidence:
        flags.append("LOW_CONFIDENCE")

    constant = std_d == 0.0
    if constant:
        flags.append("CONSTANT_DEMAND")

    # Guardrail 7: lead time longer than history -> flagged extrapolation.
    window = max(1, math.ceil(lt_periods + lt_std_periods))
    lead_gt_history = window > n or lt_periods > n
    if lead_gt_history:
        flags.append("LEAD_GT_HISTORY")

    method = "normal"
    quantile_value = 0.0
    window_count = 0
    if constant:
        # Guardrail 5: zero-variance demand. Demand contributes no
        # variance; only lead-time variability remains. With a certain
        # lead time (sigma_L = 0) safety stock is exactly 0.
        ss = z * mean_d * lt_std_periods
    elif cls.use_empirical and not lead_gt_history:
        method = "empirical"
        sums: List[float] = []
        acc = math.fsum(values[:window])
        sums.append(acc)
        for i in range(window, n):
            acc += values[i] - values[i - window]
            sums.append(acc)
        window_count = len(sums)
        quantile_value = quantile_type1(sums, cfg.service_level)
        ss = max(0.0, quantile_value - mean_d * lt_periods)
    else:
        ss = z * math.sqrt(
            lt_periods * std_d**2 + (mean_d**2) * (lt_std_periods**2)
        )

    rop = mean_d * lt_periods + ss
    position = params.on_hand + params.on_order
    days_to_stockout = (
        (position / mean_d) * period_days if mean_d > 0 else math.inf
    )

    # Censored-demand signal (guardrail 12): long zero runs may be
    # stockouts, not zero demand.
    zrun = longest_zero_run(values)
    if zrun >= cfg.zero_run_eff:
        flags.append("ZERO_RUN")

    # Recency guard (guardrail 13): trailing ~4 weeks vs full window.
    recent_mean = None
    recent_threshold = None
    k = cfg.recency_window
    if n >= 2 * k and std_d > 0:
        recent_mean = statistics.fmean(values[-k:])
        recent_threshold = cfg.recency_sigma * std_d / math.sqrt(k)
        if abs(recent_mean - mean_d) > recent_threshold:
            flags.append("RECENT_SHIFT")

    # --- PO sizing ---
    cover_periods = cfg.cover_days / period_days
    target_level = mean_d * cover_periods + ss
    rop_units = math.ceil(round(rop, 9))
    reorder = position <= rop_units
    raw_order = 0.0
    po_qty: Optional[int] = None
    if low_confidence:
        # Guardrail 6: not enough history for a hard recommendation.
        po_qty = None
    elif reorder:
        flags.append("REORDER_NOW")
        raw_order = max(target_level - position, float(params.case_pack))
        case = params.case_pack
        qty = math.ceil(round(raw_order / case, 9)) * case
        if qty < params.moq:
            qty = math.ceil(params.moq / case) * case
        # Guardrail 11: MOQ/case forcing an order far above target cover.
        if raw_order > 0 and qty > 1.5 * raw_order:
            flags.append("CASH_LOCKUP")
        po_qty = qty
    else:
        po_qty = 0

    return SkuResult(
        sku=series.sku,
        series=series,
        params=params,
        cls=cls,
        method=method,
        n=n,
        mean_d=mean_d,
        std_d=std_d,
        lt_periods=lt_periods,
        lt_std_periods=lt_std_periods,
        z=z,
        safety_stock=ss,
        rop=rop,
        position=position,
        days_to_stockout=days_to_stockout,
        po_qty=po_qty,
        target_level=target_level,
        raw_order=raw_order,
        flags=_flags_sorted(flags),
        window=window,
        window_count=window_count,
        quantile_value=quantile_value,
        recent_mean=recent_mean,
        recent_threshold=recent_threshold,
        zero_run=zrun,
    )
