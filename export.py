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

from data import fiscal_year_label
from dcf import historical_cagr
from scenarios import ScenarioSet
from valuation import GRID_G_STEPS, GRID_MIN_SPREAD, GRID_RATE_STEPS

BN = 1e9
WACC_TOP = 52          # WACC BUILD-UP section starts here on each company sheet
WACC_ROW = WACC_TOP + 13  # ...and its final WACC cell, which B6 points to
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
    built = v.wacc_parts is not None
    wacc_note = (f"live formula from WACC BUILD-UP (row {WACC_ROW}); type a % here to override"
                 if built else "your --wacc input")
    inputs = [
        (5, "Base FCF", v.base_fcf / BN, NUM, v.base_note),
        (6, "WACC (discount rate)", f"=B{WACC_ROW}" if built else v.rate, PCT, wacc_note),
        (7, "Terminal growth", v.terminal_growth, PCT, "perpetual growth after the forecast"),
        (8, "Total debt", c.total_debt / BN, NUM, ""),
        (9, "Cash", c.total_cash / BN, NUM, ""),
        (10, "Shares outstanding (bn)", c.shares / BN, "#,##0.000", ""),
        (11, "Current share price", c.price, NUM, "per share, live from Yahoo"),
    ]
    for row, label, value, fmt, note in inputs:
        is_formula = isinstance(value, str) and value.startswith("=")
        _put(ws, row, 1, label)
        _put(ws, row, 2, value, fmt, fill=None if is_formula else INPUT_FILL,
             font=BOLD if is_formula else None)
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
    # Live: headers move with the WACC (B6) and terminal growth (B7) cells, and
    # every cell re-runs the DCF on the projection row with its own (WACC, g):
    #   (sum of FCF_t / (1+r)^t  +  TV / (1+r)^n  - debt + cash) / shares
    # "n/m" where WACC is within 1 pt of g (TV = FCF / (r - g) explodes).
    _section(ws, 37, "SENSITIVITY: value per share, base case (rows = WACC, columns = terminal growth; live)")
    _header_row(ws, 38, ["WACC \\ g"])
    fcf_row, year_row = f"$B$16:${L}$16", f"$B$14:${L}$14"
    for j, dg in enumerate(GRID_G_STEPS, start=2):
        G = get_column_letter(j)
        _put(ws, 38, j, f"=$B$7{dg:+g}", PCT1, font=HEADER_FONT, fill=HEADER_FILL)
        for i, dr in enumerate(GRID_RATE_STEPS, start=39):
            r_cell, g_cell = f"$A{i}", f"{G}$38"
            dcf = (f"(SUMPRODUCT({fcf_row}/(1+{r_cell})^{year_row})"
                   f"+${L}$16*(1+{g_cell})/({r_cell}-{g_cell})/(1+{r_cell})^${L}$14"
                   f"-$B$8+$B$9)/$B$10")
            _put(ws, i, j, f'=IF({r_cell}-{g_cell}<MIN({GRID_MIN_SPREAD},$B$6-$B$7)-1E-9,"n/m",{dcf})', NUM)
    for i, dr in enumerate(GRID_RATE_STEPS, start=39):
        _put(ws, i, 1, f"=$B$6{dr:+g}", PCT, font=BOLD)
    last_grid_col = get_column_letter(1 + len(GRID_G_STEPS))
    ws.conditional_formatting.add(f"B39:{last_grid_col}{38 + len(GRID_RATE_STEPS)}", RED_TO_GREEN)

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
        _put(ws, 49, j, fiscal_year_label(year), font=BOLD)
        _put(ws, 50, j, fcf / BN, NUM)
    _put(ws, 50, 1, "Free cash flow")

    row = 52
    if v.wacc_parts:
        _write_wacc_buildup(ws, v.wacc_parts, c.market_cap)
        row = WACC_ROW + 2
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


def _write_wacc_buildup(ws: Worksheet, w: dict, market_cap: float) -> None:
    """CAPM -> WACC as live formulas. Yellow = inputs; B6 points at the result."""
    t = WACC_TOP
    _section(ws, t, "WACC BUILD-UP (CAPM; yellow cells are inputs)")
    lines = [  # (row offset, label, value or formula, format, note)
        (1, "Risk-free rate", w["risk_free"], PCT, "10-year government bond yield"),
        (2, "Beta, raw", w["raw_beta"], "0.00", "measured from past prices (Yahoo Finance)"),
        (3, "Beta, adjusted", f"=2/3*B{t+2}+1/3", "0.00", "Blume: 2/3 raw + 1/3 x 1.0 (betas drift toward 1)"),
        (4, "Equity risk premium", w["equity_risk_premium"], PCT, "extra return for owning stocks"),
        (5, "Cost of equity", f"=B{t+1}+B{t+3}*B{t+4}", PCT, "CAPM: risk-free + beta x premium"),
        (6, "Interest / debt", w["interest_over_debt"], PCT, "interest expense / total debt from filings"),
        (7, "Pre-tax cost of debt", f"=MAX(B{t+6},B{t+1})", PCT, "never below the risk-free rate"),
        (8, "Tax rate", w["tax_rate"], PCT1, "effective rate: income tax / pre-tax income"),
        (9, "After-tax cost of debt", f"=B{t+7}*(1-B{t+8})", PCT, "interest is tax-deductible"),
        (10, "Market cap (bn)", market_cap / BN, NUM, "equity at market value"),
        (11, "Weight of equity", f"=B{t+10}/(B{t+10}+B8)", PCT1, "E / (E + D), debt from B8"),
        (12, "Weight of debt", f"=1-B{t+11}", PCT1, ""),
        (13, "WACC", f"=B{t+11}*B{t+5}+B{t+12}*B{t+9}", PCT, "feeds the WACC input in B6"),
    ]
    for off, label, value, fmt, note in lines:
        formula = isinstance(value, str)
        bold = off in (5, 13)
        _put(ws, t + off, 1, label, font=BOLD if bold else None)
        _put(ws, t + off, 2, value, fmt, fill=None if formula else INPUT_FILL,
             font=BOLD if bold else None)
        _put(ws, t + off, 3, note, font=ITALIC)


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
