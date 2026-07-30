"""Regenerate the sample datasets in examples/ (deterministic, seeded).

Usage: python3 scripts/gen_samples.py
"""
from __future__ import annotations

import datetime
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLES = os.path.join(HERE, "..", "examples")

START = datetime.date(2026, 3, 18)
DAYS = 120  # ends 2026-07-15


def poisson(rng: random.Random, lam: float) -> int:
    """Knuth's algorithm - stdlib random has no poisson."""
    import math
    l = math.exp(-lam)
    k, p = 0, 1.0
    while True:
        p *= rng.random()
        if p <= l:
            return k
        k += 1


def gen_clean():
    rng = random.Random(42)
    rows = []  # (sku, date, qty)
    for i in range(DAYS):
        d = START + datetime.timedelta(days=i)
        # Smooth movers
        rows.append(("WIDGET-BLUE", d, poisson(rng, 12)))
        rows.append(("WIDGET-RED", d, poisson(rng, 6)))
        # Intermittent: sells ~30% of days, small sizes
        if rng.random() < 0.30:
            rows.append(("GADGET-XL", d, rng.randint(1, 3)))
        # Lumpy: sells ~15% of days, wildly varying sizes
        if rng.random() < 0.15:
            rows.append(("GIZMO-MINI", d, rng.choice([2, 3, 5, 8, 20, 35])))
        # Constant demand (subscription box packed daily)
        rows.append(("CABLE-2M", d, 5))
    # New SKU with only 3 weeks of history (LOW_CONFIDENCE)
    for i in range(DAYS - 20, DAYS):
        d = START + datetime.timedelta(days=i)
        rows.append(("NEWTHING-01", d, poisson(rng, 4)))

    rows = [(s, d, q) for s, d, q in rows if q > 0 or s in ("CABLE-2M", "WIDGET-BLUE", "WIDGET-RED")]
    rows.sort(key=lambda r: (r[1], r[0]))
    with open(os.path.join(EXAMPLES, "clean_sales.csv"), "w", newline="\n") as f:
        f.write("sku,date,qty\n")
        for s, d, q in rows:
            f.write(f"{s},{d.isoformat()},{q}\n")

    # Order-line variant of the same demand: split each day into 1-3 orders.
    rng2 = random.Random(7)
    with open(os.path.join(EXAMPLES, "clean_orders.csv"), "w", newline="\n") as f:
        f.write("order_id,sku,date,qty,unit_price\n")
        oid = 10000
        for s, d, q in rows:
            remaining = q
            parts = min(rng2.randint(1, 3), max(1, remaining))
            for j in range(parts):
                take = remaining - (parts - j - 1) if j == parts - 1 else max(1, remaining // (parts - j))
                take = min(take, remaining - (parts - j - 1))
                f.write(f"{oid},{s},{d.isoformat()},{take},{rng2.choice([9.99, 14.5, 24.0])}\n")
                remaining -= take
                oid += 1

    with open(os.path.join(EXAMPLES, "clean_params.csv"), "w", newline="\n") as f:
        f.write("sku,lead_time_mean,lead_time_std,moq,case_pack,on_hand,on_order\n")
        f.write("WIDGET-BLUE,14,4,100,12,150,0\n")
        f.write("WIDGET-RED,14,4,50,12,400,0\n")
        f.write("GADGET-XL,21,,10,1,4,0\n")        # missing lead_time_std -> warning
        f.write("GIZMO-MINI,30,10,50,10,60,50\n")
        f.write("CABLE-2M,7,0,20,20,80,0\n")       # constant demand, certain lead time
        f.write("NEWTHING-01,14,4,20,1,30,0\n")    # short history -> LOW_CONFIDENCE


def gen_messy():
    """Deliberately broken file exercising every validator."""
    with open(os.path.join(EXAMPLES, "messy_sales.csv"), "wb") as f:
        f.write("\xef\xbb\xbf".encode("latin-1"))  # UTF-8 BOM
        lines = [
            "SKU,Order Date,Quantity",
            "ALPHA-1,2026-06-01,10",
            "ALPHA-1,2026-06-01,4",        # duplicate sku+date (summed, warned)
            "ALPHA-1,2026-06-02,$12",      # currency symbol -> error
            "ALPHA-1,2026-06-03,",         # blank qty -> error
            "ALPHA-1,2026-06-04,NaN",      # NaN -> error
            "ALPHA-1,06/15/2026,9",        # mixed date format -> error
            "ALPHA-1,2026-06-05,-3",       # return -> clipped with warning
            "BETA-2,2026-06-01,seven",     # text qty -> error
            "BETA-2,2026-06-02,5",
            ",2026-06-03,2",               # blank sku -> error
            "GAMMA-3,2026-06-01,1",        # in sales but not in params -> warning
        ]
        f.write(("\n".join(lines) + "\n").encode("utf-8"))
    with open(os.path.join(EXAMPLES, "messy_params.csv"), "w", newline="\n") as f:
        f.write("sku,lead_time_mean,lead_time_std,moq,case_pack,on_hand,on_order\n")
        f.write("ALPHA-1,14,4,50,12,100,0\n")
        f.write("ALPHA-1,14,4,50,12,100,0\n")   # duplicate sku -> error
        f.write("BETA-2,-5,2,10,1,20,0\n")      # negative lead time -> error
        f.write("DELTA-4,10,2,2.5,6,-3,0\n")    # fractional moq + negative on_hand -> errors


if __name__ == "__main__":
    os.makedirs(EXAMPLES, exist_ok=True)
    gen_clean()
    gen_messy()
    print("Samples written to", os.path.abspath(EXAMPLES))
