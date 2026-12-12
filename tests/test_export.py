"""Tests for export.py: the workbook opens, has the right sheets and live formulas."""

import datetime as dt

import pytest
from openpyxl import load_workbook

from export import default_path, write_workbook
from scenarios import run_scenarios
from tests.test_valuation import fake_company

SETTINGS = dict(risk_free=0.042, equity_risk_premium=0.055, terminal_growth=0.025, years=5)


@pytest.fixture
def workbook(tmp_path):
    a = run_scenarios(fake_company(ticker="AAA"), wacc_override=0.10, years=5)
    b = run_scenarios(fake_company(ticker="BBB", price=10.0), wacc_override=0.09, years=5)
    path = write_workbook([a, b], tmp_path / "out.xlsx", SETTINGS)
    return load_workbook(path), a


def test_sheets_and_summary_rows(workbook):
    wb, _ = workbook
    assert wb.sheetnames == ["Summary", "AAA", "BBB"]
    s = wb["Summary"]
    assert [s["A5"].value, s["A6"].value] == ["AAA", "BBB"]
    assert s["A5"].hyperlink.location == "'AAA'!A1"   # click ticker -> its sheet
    assert s["H5"].value == "=SUMPRODUCT({0.25,0.5,0.25},E5:G5)"


def test_company_sheet_inputs_match_python(workbook):
    wb, a = workbook
    ws = wb["AAA"]
    v = a.base
    assert ws["B5"].value == pytest.approx(v.base_fcf / 1e9)      # base FCF in $bn
    assert ws["B6"].value == pytest.approx(v.rate)                 # WACC
    assert ws["B7"].value == pytest.approx(v.terminal_growth)
    assert [ws.cell(15, c).value for c in range(2, 7)] == pytest.approx(v.growth_rates)


def test_company_sheet_uses_live_formulas(workbook):
    wb, _ = workbook
    ws = wb["AAA"]
    assert ws["B16"].value == "=$B$5*(1+B15)"           # year-1 FCF from base FCF
    assert ws["C16"].value == "=B16*(1+C15)"            # each year grows the previous
    assert ws["F17"].value == "=1/(1+$B$6)^F14"         # discount factor uses the WACC cell
    assert ws["B22"].value == "=F16*(1+$B$7)/($B$6-$B$7)"  # terminal value from final year
    assert ws["B26"].value == "=B25/B10"                # value per share
    assert ws["G35"].value == "=SUMPRODUCT(B32:B34,G32:G34)"


def test_default_path():
    p = default_path(["AAPL", "VOD.L"], today=dt.date(2026, 12, 7))
    assert str(p) == "exports/dcf_AAPL_VOD.L_2026-12-07.xlsx"


def test_wacc_is_built_live_from_capm(tmp_path):
    # no --wacc override -> the sheet carries the whole CAPM build-up as formulas
    s = run_scenarios(fake_company(ticker="CAP"), risk_free=0.04, equity_risk_premium=0.05)
    ws = load_workbook(write_workbook([s], tmp_path / "w.xlsx", SETTINGS))["CAP"]
    assert ws["B6"].value == "=B65"                     # WACC input points at the build-up
    assert ws["B53"].value == pytest.approx(0.04)       # risk-free (input)
    assert ws["B54"].value == pytest.approx(1.2)        # raw beta (input)
    assert ws["B55"].value == "=2/3*B54+1/3"            # adjusted beta
    assert ws["B57"].value == "=B53+B55*B56"            # CAPM
    assert ws["B59"].value == "=MAX(B58,B53)"           # cost of debt floor
    assert ws["B65"].value == "=B63*B57+B64*B61"        # WACC
    # a calculator check of the same chain matches the Python WACC
    ke = 0.04 + (2 / 3 * 1.2 + 1 / 3) * 0.05
    w_e = ws["B62"].value / (ws["B62"].value + ws["B8"].value)
    assert w_e * ke + (1 - w_e) * 0.05 * 0.8 == pytest.approx(s.base.rate)


def test_sensitivity_grid_is_live(workbook):
    wb, _ = workbook
    ws = wb["AAA"]
    assert ws["A41"].value == "=$B$6+0"                 # middle row = the WACC cell
    assert ws["D38"].value == "=$B$7+0"                 # middle column = terminal growth
    assert ws["D41"].value.startswith("=IF($A41-D$38<MIN(0.01,$B$6-$B$7)")
    assert "SUMPRODUCT($B$16:$F$16/(1+$A41)^$B$14:$F$14)" in ws["D41"].value
