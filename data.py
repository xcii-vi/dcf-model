"""Fetch real company data for the DCF.

Sources, best first:
- SEC EDGAR (sec.py): official 10-K/10-Q figures for US companies -> cash flow,
  capex, debt, cash, shares, tax, interest.
- Yahoo Finance (yfinance): share price and beta always; the financial
  statements too when the SEC doesn't cover the company (e.g. VOD.L in London).

Two parts:
- fetch_company(ticker): downloads (SEC + Yahoo), then calls...
- build_company(...): turns the raw data into a clean CompanyData box.
  Pure logic with no internet, so it can be tested offline with fake data.

Every time a default or fallback is used, a line is added to `notes`.
Nothing is filled in silently.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field

import pandas as pd

from sec import SecFinancials, SecUnavailable, fetch_sec

DEFAULT_TAX_RATE = 0.21       # US federal statutory rate
DEFAULT_COST_OF_DEBT = 0.05   # used when interest/debt can't be computed sensibly
DEFAULT_BETA = 1.0            # "as risky as the market"
COST_OF_DEBT_RANGE = (0.01, 0.15)


class CompanyDataError(Exception):
    """Raised when a ticker is unknown or the data is too incomplete for a DCF."""


@dataclass
class CompanyData:
    ticker: str
    name: str
    currency: str
    price: float
    market_cap: float
    shares: float
    total_debt: float
    total_cash: float
    beta: float
    tax_rate: float
    pre_tax_cost_of_debt: float
    fcf_history: list[float]          # annual, oldest -> newest
    fcf_years: list[str]              # fiscal year-end dates matching fcf_history
    notes: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)  # item -> where it came from


# --- helpers ---------------------------------------------------------------


def fiscal_year_label(end_date: str) -> str:
    """'2025-12-28' -> '2025'. A 52/53-week year that ends in the first week of
    January belongs to the year before: JNJ's fiscal 2022 ended 2023-01-01."""
    year, month, day = int(end_date[:4]), int(end_date[5:7] or 0), int(end_date[8:10] or 0)
    return str(year - 1 if month == 1 and day <= 7 else year)


def _is_number(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and not math.isnan(x)


def _row(table: pd.DataFrame | None, name: str) -> pd.Series:
    """One row of a Yahoo statement, oldest -> newest, blanks dropped."""
    if table is None or table.empty or name not in table.index:
        return pd.Series(dtype=float)
    return table.loc[name].dropna().sort_index()


def _latest(table: pd.DataFrame | None, name: str) -> float | None:
    row = _row(table, name)
    return float(row.iloc[-1]) if not row.empty else None


# --- the pure parsing logic --------------------------------------------------


def _yahoo_fcf(cashflow, notes) -> pd.Series:
    fcf = _row(cashflow, "Free Cash Flow")
    if fcf.empty:
        ocf = _row(cashflow, "Operating Cash Flow")
        capex = _row(cashflow, "Capital Expenditure")  # Yahoo reports capex as negative
        fcf = (ocf + capex).dropna()
        if not fcf.empty:
            notes.append("No 'Free Cash Flow' row -> computed as operating cash flow + capex.")
    return fcf


def _yahoo_tax(financials, notes) -> float:
    tax_rate = _latest(financials, "Tax Rate For Calcs")
    if tax_rate is not None and 0 <= tax_rate < 0.5:
        return tax_rate
    provision = _latest(financials, "Tax Provision")
    pretax = _latest(financials, "Pretax Income")
    if provision is not None and pretax and pretax > 0 and 0 <= provision / pretax < 0.5:
        notes.append("Tax rate computed as tax provision / pre-tax income.")
        return provision / pretax
    notes.append(f"Tax rate unavailable -> default {DEFAULT_TAX_RATE:.0%}.")
    return DEFAULT_TAX_RATE


def build_company(
    ticker: str,
    info: dict,
    cashflow: pd.DataFrame | None = None,
    financials: pd.DataFrame | None = None,
    sec: SecFinancials | None = None,
) -> CompanyData:
    """Clean raw data into a CompanyData. With `sec`, the SEC's figures win. No internet here."""
    notes: list[str] = list(sec.notes) if sec else []
    sources: dict[str, str] = {}
    info = info or {}
    yahoo = "Yahoo Finance"

    # Price: no price usually means Yahoo doesn't know the ticker.
    price = info.get("currentPrice") or info.get("regularMarketPrice")
    if not _is_number(price):
        raise CompanyDataError(
            f"No price found for '{ticker}'. Check the ticker symbol "
            f"(e.g. AAPL, MSFT, or VOD.L for London)."
        )
    sources["Share price"] = yahoo

    # Free cash flow history
    if sec:
        fcf_values, fcf_years = sec.fcf_history, sec.fcf_years
        sources["Free cash flow"] = (f"SEC 10-K filings, FY {fiscal_year_label(fcf_years[0])}–{fiscal_year_label(fcf_years[-1])} "
                                     f"(operating cash flow − capex)")
    else:
        fcf = _yahoo_fcf(cashflow, notes)
        if fcf.empty:
            raise CompanyDataError(f"No cash-flow statement data for '{ticker}'.")
        fcf_values = [float(v) for v in fcf.values]
        fcf_years = [str(d.date()) if hasattr(d, "date") else str(d) for d in fcf.index]
        sources["Free cash flow"] = yahoo

    # Shares outstanding
    shares = None
    if sec and sec.shares:
        shares = sec.shares
        sources["Shares"] = f"SEC filing cover page ({sec.shares_date})"
    if not _is_number(shares):
        shares = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")
        sources["Shares"] = yahoo
    market_cap = info.get("marketCap")
    if not _is_number(shares) and _is_number(market_cap):
        shares = market_cap / price
        notes.append("Shares outstanding missing -> estimated as market cap / price.")
    if not _is_number(shares) or shares <= 0:
        raise CompanyDataError(f"No shares-outstanding data for '{ticker}'.")
    if not _is_number(market_cap):
        market_cap = shares * price

    # Debt and cash (same balance sheet when they come from the SEC)
    debt = cash = None
    if sec and sec.debt is not None and sec.cash is not None:
        debt, cash = sec.debt, sec.cash
        sources["Debt & cash"] = (f"SEC balance sheet ({sec.balance_date}); "
                                  f"debt excludes leases, cash includes short-term investments")
    else:
        if sec:
            notes.append("Debt/cash not found in SEC filings -> taken from Yahoo Finance.")
        debt, cash = info.get("totalDebt"), info.get("totalCash")
        sources["Debt & cash"] = yahoo
        if not _is_number(debt):
            debt = 0.0
            notes.append("Total debt missing -> assumed 0.")
        if not _is_number(cash):
            cash = 0.0
            notes.append("Total cash missing -> assumed 0.")

    beta = info.get("beta")
    sources["Beta"] = yahoo
    if not _is_number(beta):
        beta = DEFAULT_BETA
        notes.append(f"Beta missing -> default {DEFAULT_BETA}.")

    # Effective tax rate
    if sec and sec.tax_rate is not None:
        tax_rate = sec.tax_rate
        sources["Tax rate"] = "SEC 10-K (income tax / pre-tax income)"
    else:
        tax_rate = _yahoo_tax(financials, notes)
        sources["Tax rate"] = "default" if tax_rate == DEFAULT_TAX_RATE else yahoo

    # Pre-tax cost of debt = interest expense / total debt
    if sec:
        interest = sec.interest_expense
        interest_source = f"SEC 10-K interest expense ({sec.interest_year})"
    else:
        interest_row = _row(financials, "Interest Expense")
        interest = float(interest_row.iloc[-1]) if not interest_row.empty else None
        interest_source = yahoo
        if interest is not None and interest_row.index[-1] != max(financials.columns):
            notes.append(
                f"Latest interest expense is from {interest_row.index[-1].date()} "
                f"(newer years not reported) -> cost of debt may be stale."
            )
    lo, hi = COST_OF_DEBT_RANGE
    if interest is not None and debt > 0 and lo <= abs(interest) / debt <= hi:
        cost_of_debt = abs(interest) / debt
        sources["Cost of debt"] = interest_source + " / debt"
    else:
        cost_of_debt = DEFAULT_COST_OF_DEBT
        sources["Cost of debt"] = "default"
        if debt > 0:
            notes.append(
                f"Cost of debt not computable from interest/debt -> default {DEFAULT_COST_OF_DEBT:.1%}."
            )

    # Currency mismatch check (e.g. foreign companies listed in the US)
    currency = info.get("currency") or "?"
    fin_currency = "USD" if sec else info.get("financialCurrency")
    if fin_currency and fin_currency != currency:
        notes.append(
            f"WARNING: statements are in {fin_currency} but the price is in {currency}. "
            f"Per-share value is NOT comparable to the price without conversion."
        )

    return CompanyData(
        ticker=ticker.upper(),
        name=info.get("longName") or info.get("shortName") or (sec.name if sec else "") or ticker.upper(),
        currency=currency,
        price=float(price),
        market_cap=float(market_cap),
        shares=float(shares),
        total_debt=float(debt),
        total_cash=float(cash),
        beta=float(beta),
        tax_rate=float(tax_rate),
        pre_tax_cost_of_debt=float(cost_of_debt),
        fcf_history=[float(v) for v in fcf_values],
        fcf_years=list(fcf_years),
        notes=notes,
        sources=sources,
    )


# --- the internet part -----------------------------------------------------


def fetch_company(ticker: str) -> CompanyData:
    """Official SEC figures when available, Yahoo for price/beta and as the fallback."""
    import yfinance as yf  # imported here so offline tests never need it

    if os.environ.get("VERCEL"):  # serverless: only /tmp is writable
        yf.set_tz_cache_location("/tmp/py-yfinance")

    t = yf.Ticker(ticker)
    try:
        info = t.info
    except Exception as e:  # network errors, Yahoo hiccups, unknown tickers
        raise CompanyDataError(f"Couldn't download data for '{ticker}': {e}") from e

    sec, sec_problem = None, None
    try:
        sec = fetch_sec(ticker)
    except SecUnavailable as e:
        sec_problem = e

    cashflow = financials = None
    if sec is None:  # only ask Yahoo for statements when the SEC can't help
        try:
            cashflow, financials = t.cashflow, t.financials
        except Exception as e:
            raise CompanyDataError(f"Couldn't download data for '{ticker}': {e}") from e

    company = build_company(ticker, info, cashflow, financials, sec=sec)
    if sec_problem is not None:
        company.sources["Free cash flow"] += f" (SEC: {sec_problem})"
        if sec_problem.warn:
            company.notes.append(f"SEC data not used ({sec_problem}) -> statements from Yahoo Finance.")
    return company
