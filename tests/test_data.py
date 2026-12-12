"""Offline tests for data.py using fake Yahoo-shaped tables (no internet)."""

import pandas as pd
import pytest

from data import DEFAULT_COST_OF_DEBT, CompanyDataError, build_company, fiscal_year_label

# Yahoo layout: rows = line items, columns = fiscal year-ends, NEWEST FIRST.
YEARS = pd.to_datetime(["2026-09-30", "2025-09-30", "2024-09-30", "2023-09-30"])


def fake_table(rows: dict) -> pd.DataFrame:
    return pd.DataFrame(rows, index=YEARS).T


GOOD_INFO = {
    "longName": "Fake Corp", "currency": "USD", "financialCurrency": "USD",
    "currentPrice": 50.0, "marketCap": 5_000.0, "sharesOutstanding": 100.0,
    "totalDebt": 1_000.0, "totalCash": 300.0, "beta": 1.2,
}
GOOD_CASHFLOW = fake_table({"Free Cash Flow": [400, 300, 250, float("nan")]})
GOOD_FIN = fake_table({
    "Tax Rate For Calcs": [0.20, 0.19, 0.21, float("nan")],
    "Interest Expense": [40, 35, 30, float("nan")],
})


def test_parses_a_clean_company():
    c = build_company("fake", GOOD_INFO, GOOD_CASHFLOW, GOOD_FIN)
    assert c.ticker == "FAKE"
    assert c.name == "Fake Corp"
    assert c.price == 50 and c.shares == 100
    assert c.fcf_history == [250, 300, 400]           # flipped to oldest -> newest, blank dropped
    assert c.fcf_years == ["2024-09-30", "2025-09-30", "2026-09-30"]
    assert c.tax_rate == pytest.approx(0.20)          # latest year
    assert c.pre_tax_cost_of_debt == pytest.approx(0.04)  # 40 / 1000
    assert c.notes == []                              # nothing had to be guessed


def test_missing_interest_falls_back_and_says_so():
    # Apple-style: interest expense not reported in recent years
    fin = fake_table({"Tax Rate For Calcs": [0.2, 0.2, 0.2, 0.2],
                      "Interest Expense": [float("nan")] * 4})
    c = build_company("fake", GOOD_INFO, GOOD_CASHFLOW, fin)
    assert c.pre_tax_cost_of_debt == DEFAULT_COST_OF_DEBT
    assert any("Cost of debt" in n for n in c.notes)


def test_fcf_computed_from_ocf_and_capex_when_missing():
    cf = fake_table({"Operating Cash Flow": [500, 400, 300, 200],
                     "Capital Expenditure": [-100, -100, -50, -50]})
    c = build_company("fake", GOOD_INFO, cf, GOOD_FIN)
    assert c.fcf_history == [150, 250, 300, 400]
    assert any("operating cash flow + capex" in n for n in c.notes)


def test_missing_beta_and_tax_use_defaults():
    info = {**GOOD_INFO, "beta": None}
    c = build_company("fake", info, GOOD_CASHFLOW, None)
    assert c.beta == 1.0
    assert c.tax_rate == pytest.approx(0.21)
    assert len(c.notes) >= 2


def test_currency_mismatch_warns():
    info = {**GOOD_INFO, "currency": "USD", "financialCurrency": "TWD"}
    c = build_company("fake", info, GOOD_CASHFLOW, GOOD_FIN)
    assert any("WARNING" in n and "TWD" in n for n in c.notes)


def test_unknown_ticker_gives_friendly_error():
    with pytest.raises(CompanyDataError, match="Check the ticker"):
        build_company("zzzzz", {}, None, None)


def test_no_cashflow_data_errors():
    with pytest.raises(CompanyDataError, match="cash-flow"):
        build_company("fake", GOOD_INFO, pd.DataFrame(), GOOD_FIN)


def test_stale_interest_expense_is_flagged():
    # Interest only reported in the oldest year (Apple's real pattern)
    fin = fake_table({"Tax Rate For Calcs": [0.2, 0.2, 0.2, 0.2],
                      "Interest Expense": [float("nan"), float("nan"), float("nan"), 40]})
    c = build_company("fake", GOOD_INFO, GOOD_CASHFLOW, fin)
    assert c.pre_tax_cost_of_debt == pytest.approx(0.04)
    assert any("2023-09-30" in n and "stale" in n for n in c.notes)


def test_sec_figures_win_and_sources_are_labelled():
    from sec import SecFinancials

    sec = SecFinancials(
        cik=1, name="Fake Corp", fcf_history=[100.0, 120.0], fcf_years=["2025-09-30", "2026-09-30"],
        cash=500.0, debt=2_000.0, balance_date="2026-09-30", shares=90.0, shares_date="2026-10-20",
        tax_rate=0.18, interest_expense=100.0, interest_year="2026-09-30")
    c = build_company("fake", GOOD_INFO, sec=sec)     # no Yahoo statements needed
    assert c.fcf_history == [100, 120]
    assert (c.total_debt, c.total_cash, c.shares) == (2_000, 500, 90)
    assert c.tax_rate == 0.18
    assert c.pre_tax_cost_of_debt == pytest.approx(0.05)   # 100 / 2000
    assert c.price == 50 and c.beta == 1.2                  # still from Yahoo
    assert c.sources["Free cash flow"].startswith("SEC")
    assert c.sources["Share price"] == "Yahoo Finance"


def test_fiscal_year_label_handles_52_53_week_years():
    assert fiscal_year_label("2025-12-28") == "2025"
    assert fiscal_year_label("2023-01-01") == "2022"   # JNJ's fiscal 2022
    assert fiscal_year_label("2026-01-25") == "2026"   # NVDA calls this fiscal 2026
    assert fiscal_year_label("2024-06-30") == "2024"
