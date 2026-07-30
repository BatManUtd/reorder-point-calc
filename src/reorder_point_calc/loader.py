"""CSV loading and schema validation.

Everything here is about surviving real-world CSV exports: UTF-8 BOMs,
odd encodings, currency symbols in qty columns, mixed date formats,
order-line exports vs pre-aggregated files.

All problems are collected (never raised mid-file) so `validate` can
report every issue with a row number in one pass.
"""
from __future__ import annotations

import csv
import datetime
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Problem reporting
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """A validation problem tied to a file and (1-based) row number.

    row 0 means a file-level problem (e.g. missing column).
    """

    file: str
    row: int
    message: str

    def __str__(self) -> str:
        if self.row:
            return f"{self.file}: row {self.row}: {self.message}"
        return f"{self.file}: {self.message}"


# ---------------------------------------------------------------------------
# Encoding-tolerant reading
# ---------------------------------------------------------------------------

_ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")


def _open_decoded(path: str) -> Tuple[str, Optional[str]]:
    """Read a whole file, trying UTF-8 (BOM-tolerant) first.

    Returns (text, note). note is a human-readable message when a
    fallback encoding was used.
    """
    last_err: Optional[Exception] = None
    for enc in _ENCODINGS:
        try:
            with open(path, "r", newline="", encoding=enc) as fh:
                text = fh.read()
            note = None
            if enc != "utf-8-sig":
                note = (
                    f"NOTE: {path}: file is not valid UTF-8; "
                    f"decoded as {enc}. Re-export as UTF-8 if characters look wrong."
                )
            return text, note
        except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 never fails
            last_err = exc
    raise OSError(f"could not decode {path}: {last_err}")


def _norm_header(name: str) -> str:
    return name.lstrip("﻿").strip().lower().replace(" ", "_")


# ---------------------------------------------------------------------------
# Numeric parsing (reject currency symbols, NaN, blanks — with clear messages)
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(r"^[+-]?\d+(\.\d+)?$")
_BAD_NUMERIC_WORDS = {"nan", "inf", "-inf", "+inf", "infinity", "-infinity", "null", "none", "na", "n/a"}


def parse_number(raw: str) -> Tuple[Optional[float], Optional[str]]:
    """Parse a quantity-like field. Returns (value, error_message)."""
    s = raw.strip()
    if s == "":
        return None, "blank value (expected a number)"
    if s.lower() in _BAD_NUMERIC_WORDS:
        return None, f"'{raw}' is not a usable number (NaN/null placeholders are rejected)"
    if "," in s:
        return None, f"'{raw}' contains a comma; remove thousands separators (e.g. 1234 not 1,234)"
    if not _NUM_RE.match(s):
        return None, (
            f"'{raw}' is not numeric (currency symbols, units and other text are not allowed)"
        )
    return float(s), None


def parse_int(raw: str, minimum: int) -> Tuple[Optional[int], Optional[str]]:
    """Parse an integer field with a lower bound."""
    val, err = parse_number(raw)
    if err:
        return None, err
    assert val is not None
    if val != int(val):
        return None, f"'{raw.strip()}' must be a whole number"
    ival = int(val)
    if ival < minimum:
        return None, f"'{raw.strip()}' must be >= {minimum}"
    return ival, None


# ---------------------------------------------------------------------------
# Date format detection
# ---------------------------------------------------------------------------

DATE_FORMATS = [
    ("%Y-%m-%d", "ISO YYYY-MM-DD"),
    ("%Y/%m/%d", "YYYY/MM/DD"),
    ("%m/%d/%Y", "MM/DD/YYYY"),
    ("%d/%m/%Y", "DD/MM/YYYY"),
    ("%m-%d-%Y", "MM-DD-YYYY"),
    ("%d-%m-%Y", "DD-MM-YYYY"),
]


def _try_format(fmt: str, values) -> bool:
    for v in values:
        try:
            datetime.datetime.strptime(v, fmt)
        except ValueError:
            return False
    return True


def detect_date_format(
    distinct: Dict[str, int], path: str, forced: Optional[str]
) -> Tuple[Optional[str], List[Problem], Optional[str]]:
    """Choose a single strptime format for every date string in a file.

    distinct maps raw date string -> first row number it appeared on.
    Returns (format, problems, note).
    """
    values = sorted(distinct)
    if not values:
        return None, [], None
    if forced:
        problems = [
            Problem(path, distinct[v], f"date '{v}' does not match --date-format {forced}")
            for v in values
            if not _try_format(forced, [v])
        ]
        return (forced if not problems else None), problems, None

    winners = [(fmt, label) for fmt, label in DATE_FORMATS if _try_format(fmt, values)]
    if winners:
        fmt, label = winners[0]
        if fmt == "%Y-%m-%d":
            return fmt, [], None  # ISO: the preferred, unambiguous case
        # A non-ISO format was needed. If several non-ISO formats fit every
        # date (e.g. all days <= 12), the file is genuinely ambiguous.
        non_iso = [w for w in winners if w[0] not in ("%Y-%m-%d", "%Y/%m/%d")]
        if len(non_iso) > 1 and fmt not in ("%Y-%m-%d", "%Y/%m/%d"):
            labels = ", ".join(lbl for _, lbl in non_iso)
            return (
                None,
                [
                    Problem(
                        path,
                        0,
                        "ambiguous date format: every date parses as any of "
                        f"[{labels}]. Use ISO YYYY-MM-DD, or pass --date-format "
                        "(e.g. --date-format %m/%d/%Y).",
                    )
                ],
                None,
            )
        note = f"NOTE: {path}: detected date format {label} (dates are not ISO)."
        return fmt, [], note

    # No single format parses everything: report the offenders under the
    # format that explains the most rows.
    best_fmt, best_label, best_ok = None, None, -1
    for fmt, label in DATE_FORMATS:
        ok = sum(1 for v in values if _try_format(fmt, [v]))
        if ok > best_ok:
            best_fmt, best_label, best_ok = fmt, label, ok
    problems = [
        Problem(
            path,
            distinct[v],
            f"date '{v}' is not parseable as {best_label} "
            "(mixed or malformed date formats; use ISO YYYY-MM-DD throughout)",
        )
        for v in values
        if not _try_format(best_fmt, [v])
    ]
    return None, problems, None


# ---------------------------------------------------------------------------
# Sales file
# ---------------------------------------------------------------------------

SALES_ALIASES = {
    "sku": {"sku", "sku_id", "product", "product_id", "product_code", "item", "item_id", "variant_sku"},
    "date": {"date", "day", "order_date", "sale_date", "week", "period", "created_at"},
    "qty": {"qty", "quantity", "units", "units_sold", "qty_sold", "quantity_sold"},
}


@dataclass
class SalesData:
    """Aggregated sales: per-SKU, per-date quantity (negatives already clipped)."""

    by_sku: Dict[str, Dict[datetime.date, float]] = field(default_factory=dict)
    dup_rows: Dict[str, int] = field(default_factory=dict)  # sku -> duplicate row count
    neg_clipped: Dict[str, int] = field(default_factory=dict)  # sku -> clipped row count
    mode: str = "aggregated"  # or "orderline"
    notes: List[str] = field(default_factory=list)
    total_rows: int = 0


def _map_columns(fieldnames, aliases, path: str):
    """Map canonical column names to actual CSV headers. Returns (mapping, extras, problems)."""
    problems: List[Problem] = []
    if not fieldnames:
        return {}, [], [Problem(path, 0, "file is empty or has no header row")]
    normed = {_norm_header(f): f for f in fieldnames if f is not None}
    mapping = {}
    used = set()
    for canon, names in aliases.items():
        found = sorted(n for n in normed if n in names)
        if not found:
            problems.append(
                Problem(
                    path,
                    0,
                    f"missing required column '{canon}' "
                    f"(accepted names: {', '.join(sorted(names))}; "
                    f"found columns: {', '.join(sorted(normed)) or 'none'})",
                )
            )
        else:
            mapping[canon] = normed[found[0]]
            used.add(found[0])
    extras = sorted(n for n in normed if n not in used)
    return mapping, extras, problems


def load_sales(
    path: str, date_format: Optional[str] = None
) -> Tuple[SalesData, List[Problem]]:
    """Load and aggregate a sales CSV (pre-aggregated or order-line).

    Streams rows; memory is bounded by distinct (sku, date) pairs.
    """
    data = SalesData()
    problems: List[Problem] = []
    try:
        text, enc_note = _open_decoded(path)
    except OSError as exc:
        return data, [Problem(path, 0, str(exc))]
    if enc_note:
        data.notes.append(enc_note)

    reader = csv.DictReader(text.splitlines())
    mapping, extras, col_problems = _map_columns(reader.fieldnames, SALES_ALIASES, path)
    problems.extend(col_problems)
    if col_problems:
        return data, problems

    # Extra columns (order_id, price, channel, ...) mean this is an
    # order-line export: multiple rows per sku/date are expected, so
    # duplicate warnings are suppressed and rows are simply summed.
    data.mode = "orderline" if extras else "aggregated"
    if extras:
        data.notes.append(
            f"NOTE: {path}: extra columns ({', '.join(extras)}) - treating file as "
            "order-line export and aggregating rows per SKU per date."
        )

    agg: Dict[Tuple[str, str], float] = {}
    seen: Dict[Tuple[str, str], int] = {}
    distinct_dates: Dict[str, int] = {}

    for i, row in enumerate(reader, start=2):
        data.total_rows += 1
        sku = (row.get(mapping["sku"]) or "").strip()
        rawdate = (row.get(mapping["date"]) or "").strip()
        rawqty = row.get(mapping["qty"]) or ""
        if not sku:
            problems.append(Problem(path, i, "blank sku"))
            continue
        if not rawdate:
            problems.append(Problem(path, i, "blank date"))
            continue
        qty, err = parse_number(rawqty)
        if err:
            problems.append(Problem(path, i, f"qty {err}"))
            continue
        assert qty is not None
        if qty < 0:
            # Returns / adjustments: clip to zero so they can never feed
            # negative values into demand statistics (guardrail 4).
            data.neg_clipped[sku] = data.neg_clipped.get(sku, 0) + 1
            qty = 0.0
        key = (sku, rawdate)
        agg[key] = agg.get(key, 0.0) + qty
        seen[key] = seen.get(key, 0) + 1
        distinct_dates.setdefault(rawdate, i)

    fmt, date_problems, date_note = detect_date_format(distinct_dates, path, date_format)
    problems.extend(date_problems)
    if date_note:
        data.notes.append(date_note)
    if fmt is None and distinct_dates:
        return data, problems

    if data.mode == "aggregated":
        for (sku, _), count in sorted(seen.items()):
            if count > 1:
                data.dup_rows[sku] = data.dup_rows.get(sku, 0) + (count - 1)

    for (sku, rawdate), qty in agg.items():
        d = datetime.datetime.strptime(rawdate, fmt).date()
        data.by_sku.setdefault(sku, {})
        data.by_sku[sku][d] = data.by_sku[sku].get(d, 0.0) + qty

    if not data.by_sku and not problems:
        problems.append(Problem(path, 0, "no data rows found"))
    return data, problems


# ---------------------------------------------------------------------------
# Params file
# ---------------------------------------------------------------------------

PARAMS_ALIASES = {
    "sku": {"sku", "sku_id", "product", "product_id", "item", "item_id"},
    "lead_time_mean": {"lead_time_mean", "lead_time", "lead_time_days", "lt_mean"},
    "lead_time_std": {"lead_time_std", "lt_std", "lead_time_stdev"},
    "moq": {"moq", "min_order_qty", "minimum_order_quantity"},
    "case_pack": {"case_pack", "case_size", "case_qty", "pack_size"},
    "on_hand": {"on_hand", "onhand", "stock", "inventory", "qty_on_hand"},
    "on_order": {"on_order", "onorder", "open_po", "inbound", "qty_on_order"},
}
_OPTIONAL_PARAM_COLS = {"lead_time_std"}


@dataclass
class SkuParams:
    sku: str
    lead_time_mean: float  # days
    lead_time_std: float  # days
    lt_std_defaulted: bool
    moq: int
    case_pack: int
    on_hand: float
    on_order: float
    moq_rounded_to_case: bool = False


def load_params(path: str) -> Tuple[Dict[str, SkuParams], List[Problem], List[str]]:
    """Load the per-SKU parameters CSV. Returns (params_by_sku, problems, notes)."""
    problems: List[Problem] = []
    notes: List[str] = []
    out: Dict[str, SkuParams] = {}
    try:
        text, enc_note = _open_decoded(path)
    except OSError as exc:
        return out, [Problem(path, 0, str(exc))], notes
    if enc_note:
        notes.append(enc_note)

    reader = csv.DictReader(text.splitlines())
    required = {k: v for k, v in PARAMS_ALIASES.items() if k not in _OPTIONAL_PARAM_COLS}
    mapping, _, col_problems = _map_columns(reader.fieldnames, required, path)
    problems.extend(col_problems)
    if col_problems:
        return out, problems, notes
    # Optional column
    opt_map, _, _ = _map_columns(
        reader.fieldnames, {"lead_time_std": PARAMS_ALIASES["lead_time_std"]}, path
    )
    lt_std_col = opt_map.get("lead_time_std")

    for i, row in enumerate(reader, start=2):
        sku = (row.get(mapping["sku"]) or "").strip()
        if not sku:
            problems.append(Problem(path, i, "blank sku"))
            continue
        if sku in out:
            problems.append(Problem(path, i, f"duplicate params row for sku '{sku}'"))
            continue
        row_problems: List[Problem] = []

        def num(col: str, minimum: float) -> Optional[float]:
            val, err = parse_number(row.get(mapping[col]) or "")
            if err:
                row_problems.append(Problem(path, i, f"{col} {err}"))
                return None
            assert val is not None
            if val < minimum:
                row_problems.append(Problem(path, i, f"{col} must be >= {minimum:g} (got {val:g})"))
                return None
            return val

        def integer(col: str, minimum: int) -> Optional[int]:
            val, err = parse_int(row.get(mapping[col]) or "", minimum)
            if err:
                row_problems.append(Problem(path, i, f"{col} {err}"))
            return val

        lt_mean = num("lead_time_mean", 0.0)
        if lt_mean is not None and lt_mean <= 0:
            row_problems.append(Problem(path, i, f"lead_time_mean must be > 0 (got {lt_mean:g})"))
            lt_mean = None
        moq = integer("moq", 0)
        case_pack = integer("case_pack", 1)
        on_hand = num("on_hand", 0.0)
        on_order = num("on_order", 0.0)

        lt_std: Optional[float] = None
        lt_defaulted = False
        raw_std = (row.get(lt_std_col) or "").strip() if lt_std_col else ""
        if raw_std:
            val, err = parse_number(raw_std)
            if err:
                row_problems.append(Problem(path, i, f"lead_time_std {err}"))
            elif val is not None and val < 0:
                row_problems.append(Problem(path, i, f"lead_time_std must be >= 0 (got {val:g})"))
            else:
                lt_std = val
        if row_problems:
            problems.extend(row_problems)
            continue
        assert lt_mean is not None and moq is not None and case_pack is not None
        assert on_hand is not None and on_order is not None
        if lt_std is None:
            # Guardrail 9: documented default heuristic, loudly reported.
            lt_std = 0.3 * lt_mean
            lt_defaulted = True
            notes.append(
                f"WARNING: {path}: row {i}: sku '{sku}' has no lead_time_std; "
                f"defaulting to 0.3 x lead_time_mean = {lt_std:.2f} days. "
                "Measure your supplier variability and fill this in."
            )
        moq_rounded = False
        if case_pack > 1 and moq % case_pack != 0:
            new_moq = ((moq + case_pack - 1) // case_pack) * case_pack
            notes.append(
                f"WARNING: {path}: row {i}: sku '{sku}' moq {moq} is not a multiple of "
                f"case_pack {case_pack}; using {new_moq}."
            )
            moq = new_moq
            moq_rounded = True
        out[sku] = SkuParams(
            sku=sku,
            lead_time_mean=lt_mean,
            lead_time_std=lt_std,
            lt_std_defaulted=lt_defaulted,
            moq=moq,
            case_pack=case_pack,
            on_hand=on_hand,
            on_order=on_order,
            moq_rounded_to_case=moq_rounded,
        )
    if not out and not problems:
        problems.append(Problem(path, 0, "no data rows found"))
    return out, problems, notes
