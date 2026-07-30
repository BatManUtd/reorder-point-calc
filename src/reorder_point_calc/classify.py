"""Demand classification (Syntetos-Boylan quadrants).

ADI  = average inter-demand interval = n_periods / n_periods_with_demand
CV^2 = squared coefficient of variation of the NONZERO demand sizes

Cutoffs (standard in the intermittent-demand literature):
  ADI  > 1.32  -> demand arrives infrequently
  CV^2 > 0.49  -> demand sizes are erratic

Classes reported:
  smooth       ADI <= 1.32 and CV^2 <= 0.49  (normal approximation is OK)
  intermittent ADI  > 1.32 and CV^2 <= 0.49
  lumpy        CV^2 > 0.49 (covers both 'erratic' and 'lumpy' quadrants;
               either way the normal approximation is unsafe)

Anything not 'smooth' uses empirical-quantile safety stock (guardrail 8).
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import List

ADI_CUTOFF = 1.32
CV2_CUTOFF = 0.49


@dataclass(frozen=True)
class Classification:
    adi: float
    cv2: float
    demand_class: str  # smooth | intermittent | lumpy

    @property
    def use_empirical(self) -> bool:
        return self.demand_class != "smooth"


def classify(values: List[float]) -> Classification:
    """Classify a zero-filled demand series. Requires at least one sale."""
    n = len(values)
    nonzero = [v for v in values if v > 0]
    p = len(nonzero)
    if p == 0:
        raise ValueError("cannot classify a series with no demand")
    adi = n / p
    if p >= 2:
        mean_size = statistics.fmean(nonzero)
        std_size = statistics.stdev(nonzero)  # sample std of the sizes
        cv2 = (std_size / mean_size) ** 2 if mean_size > 0 else 0.0
    else:
        cv2 = 0.0
    if adi <= ADI_CUTOFF and cv2 <= CV2_CUTOFF:
        cls = "smooth"
    elif cv2 <= CV2_CUTOFF:
        cls = "intermittent"
    else:
        cls = "lumpy"
    return Classification(adi=adi, cv2=cv2, demand_class=cls)
