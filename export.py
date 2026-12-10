"""Export valuations to a formatted Excel workbook with LIVE formulas.

- Summary sheet: one row per company, ticker links to its sheet.
- One sheet per company. Yellow cells are inputs, and the projection +
  valuation are real Excel formulas, so changing WACC (or any input)
  recalculates everything in Excel.
- Scenario values come from Python; the weighted value is a live SUMPRODUCT.

Units on company sheets: $ billions, except per-share values.
"""

from __future__ import annotations

import datetime as dt
import io
import re
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.worksheet import Worksheet

from dcf import historical_cagr
from scenarios import ScenarioSet

BN = 1e9
PCT = "0.00%"
PCT1 = "0.0%"
NUM = "#,##0.00"
INPUT_FILL = PatternFill("solid", fgColor="FFF2CC")     # yellow = editable input
HEADER_FILL = PatternFill("solid", fgColor="1F3864")    # dark blue
SECTION_FONT = Font(bold=True, size=12, color="1F3864")
HEADER_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=14)
BOLD = Font(bold=True)
ITALIC = Font(italic=True, color="666666")
LINK_FONT = Font(color="0563C1", underline="single")
RED_TO_GREEN = ColorScaleRule(start_type="min", start_color="F8696B",
                              mid_type="percentile", mid_value=50, mid_color="FFEB84",
                              end_type="max", end_color="63BE7B")


def default_path(tickers: list[str], folder: str = "exports", today: dt.date | None = None) -> Path:
    today = today or dt.date.today()
    name = "_".join(_safe(t) for t in tickers[:6]) + ("_etc" if len(tickers) > 6 else "")
    return Path(folder) / f"dcf_{name}_{today.isoformat()}.xlsx"


def _safe(text: str) -> str:
    """Excel sheet/file-safe: drop the characters Excel forbids, max 31 chars."""
    return re.sub(r'[\\/?*\[\]:]', "-", text)[:31]


def _header_row(ws: Worksheet, row: int, labels: list[str], start_col: int = 1) -> None:
    for i, label in enumerate(labels):
        c = ws.cell(row=row, column=start_col + i, value=label)
        c.font, c.fill = HEADER_FONT, HEADER_FILL
        c.alignment = Alignment(horizontal="center", wrap_text=True)


def _section(ws: Worksheet, row: int, title: str) -> None:
    ws.cell(row=row, column=1, value=title).font = SECTION_FONT


def _put(ws: Worksheet, row: int, col: int, value, fmt: str | None = None,
         font: Font | None = None, fill: PatternFill | None = None):
    c = ws.cell(row=row, column=col, value=value)
    if fmt:
        c.number_format = fmt
    if font:
        c.font = font
    if fill:
        c.fill = fill
    return c


# --- Summary sheet -----------------------------------------------------------


def _write_summary(ws: Worksheet, results: list[ScenarioSet], settings: dict) -> None:
    ws["A1"] = "DCF comparison"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = (f"Generated {dt.date.today().isoformat()} | risk-free {settings['risk_free']:.2%} | "
                f"ERP {settings['equity_risk_premium']:.2%} | terminal growth {settings['terminal_growth']:.2%} | "
                f"{settings['years']}-year forecast | scenarios weighted 25/50/25")
    ws["A2"].font = ITALIC

    headers = ["Ticker", "Company", "Currency", "Price", "Bear", "Base", "Bull",
               "Weighted value", "Weighted upside", "WACC", "Hist. FCF CAGR",
               "Market-implied growth", "TV % of EV", "Data notes"]
    _header_row(ws, 4, headers)
    for i, r in enumerate(results, start=5):
        c, b = r.company, r.base
        hist = historical_cagr(c.fcf_history)
        link = _put(ws, i, 1, c.ticker, font=LINK_FONT)
        link.hyperlink = Hyperlink(ref=link.coordinate, location=f"'{_safe(c.ticker)}'!A1")
        _put(ws, i, 2, c.name)
        _put(ws, i, 3, c.currency)
        _put(ws, i, 4, c.price, NUM)
        for col, name in zip((5, 6, 7), ("Bear", "Base", "Bull")):
            _put(ws, i, col, r.valuations[name].price_per_share, NUM)
        probs = ",".join(f"{s.probability:g}" for s in r.inputs)  # Bear, Base, Bull = columns E, F, G
        _put(ws, i, 8, f"=SUMPRODUCT({{{probs}}},E{i}:G{i})", NUM, font=BOLD)
        _put(ws, i, 9, f"=H{i}/D{i}-1", PCT1, font=BOLD)
        _put(ws, i, 10, b.rate, PCT)
        _put(ws, i, 11, hist, PCT1)
        _put(ws, i, 12, b.market_implied_growth, PCT1)
        _put(ws, i, 13, b.ev["tv_share"], PCT1)
        _put(ws, i, 14, len(b.warnings))
    last = 4 + len(results)
    if results:
        ws.conditional_formatting.add(f"I5:I{last}", RED_TO_GREEN)
    ws.freeze_panes = "B5"
    widths = [10, 26, 9, 11, 11, 11, 11, 14, 14, 9, 13, 14, 11, 10]
    for col, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = w
    ws.row_dimensions[4].height = 32
    _put(ws, last + 2, 1,
         "Weighted value and upside are live formulas. Click a ticker to open its model sheet. "
         "Learning project, not investment advice.", font=ITALIC)


# --- Company sheet -----------------------------------------------------------


def _write_company(ws: Worksheet, r: ScenarioSet) -> None:
    c, v = r.company, r.base
    n = len(v.growth_rates)
    first_col, last_col = 2, 1 + n
    L = get_column_letter(last_col)                     # last projection column letter

    ws["A1"] = f"{c.name} ({c.ticker}): DCF model"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = (f"Units: {c.currency} billions except per-share. Yellow cells are inputs: "
                f"change them and the model recalculates.")
    ws["A2"].font = ITALIC

    # INPUTS (rows 4-11)
    _section(ws, 4, "INPUTS")
    wacc_note = (f"CAPM: cost of equity {v.wacc_parts['cost_of_equity']:.2%} (beta {c.beta:.2f}), "
                 f"after-tax debt {v.wacc_parts['after_tax_cost_of_debt']:.2%}, "
                 f"E/D {v.wacc_parts['weight_equity']:.0%}/{v.wacc_parts['weight_debt']:.0%}"
                 if v.wacc_parts else "your --wacc input")
    inputs = [
        (5, "Base FCF", v.base_fcf / BN, NUM, v.base_note),
        (6, "WACC (discount rate)", v.rate, PCT, wacc_note),
        (7, "Terminal growth", v.terminal_growth, PCT, "perpetual growth after the forecast"),
        (8, "Total debt", c.total_debt / BN, NUM, ""),
        (9, "Cash", c.total_cash / BN, NUM, ""),
        (10, "Shares outstanding (bn)", c.shares / BN, "#,##0.000", ""),
        (11, "Current share price", c.price, NUM, "per share, live from Yahoo"),
    ]
    for row, label, value, fmt, note in inputs:
        _put(ws, row, 1, label)
        _put(ws, row, 2, value, fmt, fill=INPUT_FILL)
        _put(ws, row, 3, note, font=ITALIC)

    # PROJECTION (rows 13-18): formulas
    _section(ws, 13, "PROJECTION")
    for label, row in (("Year", 14), ("Growth (input)", 15), ("Free cash flow", 16),
                       ("Discount factor", 17), ("PV of FCF", 18)):
        _put(ws, row, 1, label, font=BOLD if row == 14 else None)
    for t, g in enumerate(v.growth_rates, start=1):
        col = first_col + t - 1
        X = get_column_letter(col)
        prev = "$B$5" if t == 1 else f"{get_column_letter(col - 1)}16"
        _put(ws, 14, col, t, font=BOLD).alignment = Alignment(horizontal="center")
        _put(ws, 15, col, g, PCT1, fill=INPUT_FILL)
        _put(ws, 16, col, f"={prev}*(1+{X}15)", NUM)
        _put(ws, 17, col, f"=1/(1+$B$6)^{X}14", "0.0000")
        _put(ws, 18, col, f"={X}16*{X}17", NUM)

    # VALUATION (rows 20-28): formulas
    _section(ws, 20, "VALUATION")
    rows = [
        (21, "PV of forecast FCFs", f"=SUM(B18:{L}18)", NUM),
        (22, "Terminal value (at final year)", f"={L}16*(1+$B$7)/($B$6-$B$7)", NUM),
        (23, "PV of terminal value", f"=B22*{L}17", NUM),
        (24, "Enterprise value", "=B21+B23", NUM),
        (25, "Equity value (EV - debt + cash)", "=B24-B8+B9", NUM),
        (26, "Intrinsic value per share", "=B25/B10", NUM),
        (27, "Upside / downside vs price", "=B26/B11-1", PCT1),
        (28, "Terminal value % of EV", "=B23/B24", PCT1),
    ]
    for row, label, formula, fmt in rows:
        bold = row in (24, 26, 27)
        _put(ws, row, 1, label, font=BOLD if bold else None)
        _put(ws, row, 2, formula, fmt, font=BOLD if bold else None)

    # SCENARIOS (rows 30-35)
    _section(ws, 30, "SCENARIOS (values from the Python model; weighted value is live)")
    _header_row(ws, 31, ["Scenario", "Probability", "Start growth", "WACC",
                         "Terminal growth", "Base FCF", "Value / share", "Upside"])
    for i, s in enumerate(r.inputs, start=32):
        sv = r.valuations[s.name]
        _put(ws, i, 1, s.name, font=BOLD)
        _put(ws, i, 2, s.probability, "0%", fill=INPUT_FILL)
        _put(ws, i, 3, s.start_growth, PCT1)
        _put(ws, i, 4, s.wacc, PCT)
        _put(ws, i, 5, s.terminal_growth, PCT)
        _put(ws, i, 6, sv.base_fcf / BN, NUM)
        _put(ws, i, 7, sv.price_per_share, NUM)
        _put(ws, i, 8, f"=G{i}/$B$11-1", PCT1)
    _put(ws, 35, 1, "Probability-weighted", font=BOLD)
    _put(ws, 35, 2, "=SUM(B32:B34)", "0%", font=BOLD)
    _put(ws, 35, 7, "=SUMPRODUCT(B32:B34,G32:G34)", NUM, font=BOLD)
    _put(ws, 35, 8, "=G35/$B$11-1", PCT1, font=BOLD)

    # SENSITIVITY (rows 37-43)
    _section(ws, 37, "SENSITIVITY: value per share, base case (rows = WACC, columns = terminal growth)")
    grid: pd.DataFrame = v.grid
    _header_row(ws, 38, ["WACC \\ g"] + [f"{g:.1%}" for g in grid.columns])
    for i, (rate, row_vals) in enumerate(grid.iterrows(), start=39):
        _put(ws, i, 1, rate, PCT, font=BOLD)
        for j, x in enumerate(row_vals, start=2):
            _put(ws, i, j, None if pd.isna(x) else float(x), NUM)
    ws.conditional_formatting.add(f"B39:{get_column_letter(1 + len(grid.columns))}{38 + len(grid)}",
                                  RED_TO_GREEN)

    # REVERSE DCF + NOTES
    _section(ws, 45, "REVERSE DCF")
    hist = historical_cagr(c.fcf_history)
    if v.market_implied_growth is None:
        text = "Can't solve: no starting growth between -50% and +100% reproduces today's price."
    else:
        text = (f"At WACC {v.rate:.2%}, today's price implies starting FCF growth of "
                f"{v.market_implied_growth:.1%} (fading to {v.terminal_growth:.1%}); "
                f"historical FCF CAGR is {'n/a' if hist is None else f'{hist:.1%}'}.")
    _put(ws, 46, 1, text)

    _section(ws, 48, "FCF HISTORY")
    for j, (year, fcf) in enumerate(zip(c.fcf_years, c.fcf_history), start=2):
        _put(ws, 49, j, year[:4], font=BOLD)
        _put(ws, 50, j, fcf / BN, NUM)
    _put(ws, 50, 1, "Free cash flow")

    row = 52
    if c.sources:
        _section(ws, row, "DATA SOURCES")
        for item, src in c.sources.items():
            row += 1
            _put(ws, row, 1, item, font=BOLD)
            _put(ws, row, 2, src)
        row += 2
    if v.warnings:
        _section(ws, row, "WARNINGS / DATA NOTES")
        for w in v.warnings:
            row += 1
            _put(ws, row, 1, f"! {w}")

    ws.column_dimensions["A"].width = 32
    for col in range(2, max(10, last_col + 1)):
        ws.column_dimensions[get_column_letter(col)].width = 13
    ws.freeze_panes = "B4"


# --- public ----------------------------------------------------------------------


def build_workbook(results: list[ScenarioSet], settings: dict) -> Workbook:
    """Build the Summary sheet + one model sheet per company, in memory."""
    wb = Workbook()
    _write_summary(wb.active, results, settings)
    wb.active.title = "Summary"
    for r in results:
        _write_company(wb.create_sheet(_safe(r.company.ticker)), r)
    return wb


def workbook_bytes(results: list[ScenarioSet], settings: dict) -> bytes:
    """The .xlsx file as bytes (for web downloads, nothing saved to disk)."""
    buffer = io.BytesIO()
    build_workbook(results, settings).save(buffer)
    return buffer.getvalue()


def write_workbook(results: list[ScenarioSet], path: str | Path, settings: dict) -> Path:
    """Save the workbook to a file. Returns the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    build_workbook(results, settings).save(path)
    return path
