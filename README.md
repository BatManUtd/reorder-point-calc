# reorder-point-calc

A deterministic reorder-point and safety-stock calculator that works from a
sales-history CSV. No ERP, no SaaS, no API keys, no network access — pure
Python standard library.

**Who it's for:** e-commerce operators (and the ops folks/consultants who serve
them) managing roughly 20–500 SKUs who plan purchase orders in a spreadsheet.
You export sales history from Shopify/Amazon/your channel, add one small
parameters file, and get an auditable per-SKU reorder table.

**What it deliberately is not:** an EOQ optimizer (its cost inputs — true
holding cost, order cost — are unknowable for this user, so pretending to
optimize them produces false precision), a forecasting platform, or a WMS.
POs are sized by target days-of-cover, rounded up to case-pack and MOQ.

---

## Install

There is nothing to install. Requires Python 3.8+ (uses
`statistics.NormalDist`). Clone and run:

```bash
git clone <this-repo>
cd reorder-point-calc
PYTHONPATH=src python3 -m reorder_point_calc --help
```

(Or `export PYTHONPATH=src` once per shell session.)

## Quick start

```bash
# 1. Always validate first — it reports every problem with row numbers
PYTHONPATH=src python3 -m reorder_point_calc validate \
    --sales examples/clean_sales.csv --params examples/clean_params.csv --daily

# 2. The report: per-SKU table sorted by days-until-stockout
PYTHONPATH=src python3 -m reorder_point_calc report \
    --sales examples/clean_sales.csv --params examples/clean_params.csv --daily

# 3. Audit the math for any SKU
PYTHONPATH=src python3 -m reorder_point_calc explain GIZMO-MINI \
    --sales examples/clean_sales.csv --params examples/clean_params.csv --daily

# See what good error reporting looks like (this file is deliberately broken):
PYTHONPATH=src python3 -m reorder_point_calc validate \
    --sales examples/messy_sales.csv --params examples/messy_params.csv --daily
```

## Input files

### Sales CSV (`--sales`)

Two shapes are accepted; the tool tells you which one it detected:

1. **Pre-aggregated** — exactly the columns `sku,date,qty` (aliases like
   `product_id`, `order_date`, `quantity` are recognized). Duplicate
   sku+date rows are **summed with a warning**.
2. **Raw order lines** — any export with sku/date/qty columns **plus** extra
   columns (`order_id`, `unit_price`, …). Rows are aggregated per SKU per
   date internally; multiple rows per day are expected and not warned about.

Dates should be ISO `YYYY-MM-DD`. Non-ISO formats are auto-detected only when
unambiguous, and the detected format is reported explicitly; genuinely
ambiguous files (every date could be MM/DD or DD/MM) are rejected — pass
`--date-format %m/%d/%Y` (strptime syntax) to disambiguate. UTF-8 (with or
without BOM) is expected; cp1252/latin-1 files are decoded with a warning.

Quantities must be plain numbers. Currency symbols, `NaN`, blanks and
thousands separators are **rejected with row numbers**, not silently coerced.
Negative quantities (returns/adjustments) are **clipped to zero** and counted
per SKU — they never contaminate demand variance.

### Params CSV (`--params`)

One row per SKU:

| column | meaning | notes |
|---|---|---|
| `sku` | must match the sales file | duplicates rejected |
| `lead_time_mean` | supplier lead time, **days** | > 0, required |
| `lead_time_std` | lead-time std dev, days | optional; defaults to `0.3 × mean` **with a loud warning** |
| `moq` | minimum order quantity | integer ≥ 0; rounded up to a case multiple if needed |
| `case_pack` | units per case | integer ≥ 1 |
| `on_hand` | current stock | ≥ 0 |
| `on_order` | open POs already placed | ≥ 0 |

### Frequency

You must pass `--daily` or `--weekly` — the tool **never infers frequency**.
Lead times are always in days and converted internally. If you pass `--daily`
but every gap in the file is a multiple of 7 days, or `--weekly` with dates
not on a regular 7-day grid, you get an error, not a silent guess.

Within each SKU's active range, missing periods are zero-filled. Periods
**before the first recorded sale are trimmed** — "not yet stocked" is not the
same as "zero demand".

---

## Methodology — every formula, with assumptions and failure modes

### Demand statistics

Per SKU, on the zero-filled, leading-zero-trimmed series of per-period
quantities: mean `μ_d`, sample standard deviation `σ_d` (n−1 denominator).

### Demand classification (Syntetos–Boylan)

- `ADI = n_periods / n_periods_with_demand` — how often demand arrives.
- `CV² = (std of nonzero demand sizes / mean of nonzero sizes)²` — how erratic
  the sizes are.

| class | condition | safety-stock method |
|---|---|---|
| `smooth` | ADI ≤ 1.32 and CV² ≤ 0.49 | normal (z-score) |
| `intermittent` | ADI > 1.32 and CV² ≤ 0.49 | empirical quantile |
| `lumpy` | CV² > 0.49 | empirical quantile |

(The classical "erratic" quadrant — frequent but wild sizes — is bucketed as
`lumpy` here; either way the normal approximation is unsafe.) This switch is
load-bearing, not cosmetic: **most of a real catalog's long tail is
intermittent**, and the z-score formula materially misestimates safety stock
there because lead-time demand is nothing like Gaussian.

### Safety stock — normal method (smooth SKUs only)

With lead time `L` and lead-time std `σ_L` (both converted to periods), and
`z = Φ⁻¹(service level)`:

```
σ_LT = sqrt( L·σ_d²  +  μ_d²·σ_L² )
SS   = z · σ_LT
ROP  = μ_d·L + SS
```

The first variance term is demand noise accumulated over the lead time; the
second is demand exposure to lead-time noise (the standard independent-normal
composition). **Assumptions:** demand periods are i.i.d.-ish, lead time
independent of demand, both roughly normal. **Failure modes:** trends and
seasonality violate i.i.d. (see the `RECENT_SHIFT` guard); intermittent
demand violates normality (handled by classification).

### Safety stock — empirical quantile (intermittent/lumpy SKUs)

```
w   = ceil(L + σ_L)                     # one-sigma lead-time padding
sums = every consecutive w-period sum of the history
Q   = type-1 (inverse-ECDF) quantile of sums at the service level
SS  = max(0, Q − μ_d·L)
ROP = μ_d·L + SS  =  max(Q, μ_d·L)
```

No distributional assumption: the history itself is the distribution of
lead-time demand. The type-1 quantile (`sorted[⌈q·n⌉−1]`) is deterministic
and slightly conservative. **Assumptions:** history is representative of the
next lead time. **Failure modes:** short history means few windows and a
coarse quantile (see `LOW_CONFIDENCE`); a lead time longer than the history
makes windows impossible — the tool then falls back to the normal formula and
flags `LEAD_GT_HISTORY` instead of extrapolating silently.

### Zero-variance demand

If `σ_d = 0` (perfectly constant demand), the demand term vanishes:
`SS = z·μ_d·σ_L`, which is **exactly 0 when the lead time is also certain**.
Flagged `CONSTANT_DEMAND`; there is no divide-by-zero path.

### PO sizing (EOQ deliberately cut)

When inventory position (`on_hand + on_order`) ≤ ROP:

```
target = μ_d · cover_periods + SS        # --cover-days, default 30
raw    = max(target − position, case_pack)
qty    = ceil(raw / case_pack) · case_pack, then raised to MOQ (case-aligned)
```

If MOQ/case-pack forces `qty > 1.5 × raw`, the row is flagged `CASH_LOCKUP`:
your supplier's minimums, not your demand, are deciding your order size.

### Service level bounds

Accepted range is `(0.50, 0.9999]`. `1.0` is rejected with an explanation:
a 100% service level requires infinite safety stock (`Φ⁻¹(1) = ∞`). Values
≤ 0.5 imply zero-or-negative safety stock and are also rejected.

### Guards and flags

| flag | meaning |
|---|---|
| `REORDER_NOW` | position ≤ ROP |
| `LOW_CONFIDENCE` | fewer than `--min-periods` observations (default 30 daily / 12 weekly): stats are shown but **no PO quantity is recommended** — better than a confidently wrong number |
| `CONSTANT_DEMAND` | zero demand variance |
| `LEAD_GT_HISTORY` | lead time exceeds sales history; estimates are flagged extrapolation |
| `DEFAULT_LT_STD` | `lead_time_std` missing; `0.3 × mean` heuristic applied, loudly |
| `ZERO_RUN` | ≥ `--zero-run` consecutive zero periods (default 7 daily / 3 weekly): possible stockout, i.e. censored demand |
| `RECENT_SHIFT` | trailing ~4 weeks deviate from the full-window mean by more than `--recency-sigma` standard errors (default 2): trend/seasonality — the long-run mean may mislead |
| `CASH_LOCKUP` | MOQ/case forces ordering far above target cover |
| `MOQ_ROUNDED` | MOQ was not a case multiple; rounded up |
| `NEG_CLIPPED(k)` | k negative-qty rows clipped to zero |
| `DUP_ROWS(k)` | k duplicate sku+date rows summed |

### Determinism and safety

Same inputs ⇒ byte-identical output: stable sort (days-until-stockout, then
SKU), fixed float formatting, no randomness (the empirical method uses rolling
windows, not bootstrap). Exit codes: `0` ok, `1` validation/usage errors,
`2` unexpected crash. The tool reads only the two input files and writes only
`--output` (if given) — no network, ever.

---

## Limitations (honest ones)

- **Sales are censored demand.** Days you were out of stock record zero sales
  even though demand existed. Every estimate here is a floor on true demand.
  The `ZERO_RUN` flag points at likely stockout periods, and the report footer
  repeats this caveat, but the tool cannot uncensor your history.
- **No seasonality model.** The `RECENT_SHIFT` guard *detects* recent
  deviation; it does not forecast seasonal peaks. If Q4 is 3× baseline,
  shorten the window to recent representative history or plan Q4 manually.
- **The lead-time-std default (0.3 × mean) is a heuristic**, not a measurement.
  It is loudly flagged precisely so you replace it with supplier data.
- **Empirical quantiles need history.** With 60 days of history and a 30-day
  lead time you have ~30 windows; the 95th percentile of 30 points is coarse.
  `LOW_CONFIDENCE` and `LEAD_GT_HISTORY` mark where this bites.
- **Lost-sales vs backorder, substitution, promotions, multi-echelon** — all
  out of scope. This is a spreadsheet-replacement, not a planning suite.

## Development

```bash
python3 -m unittest discover -s tests -q     # run the test suite (74 tests)
python3 scripts/gen_samples.py               # regenerate example datasets
```

Layout: `src/reorder_point_calc/` (loader → series → classify → calc →
output → cli), `tests/`, `examples/`, `scripts/`. Stdlib only; every
guardrail above is covered by at least one test.

## License

MIT — see [LICENSE](LICENSE).
