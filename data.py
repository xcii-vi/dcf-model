"""Fetch real company data from Yahoo Finance (via yfinance) for the DCF.

This is the ONLY file that touches the internet. It has two parts:
- fetch_company(ticker): downloads raw tables from Yahoo, then calls...
- build_company(...): turns messy raw tables into a clean CompanyData box.
  Pure logic with no internet, so it can be tested offline with fake tables.

Every time a default or fallback is used, a line is added to `notes`.
Nothing is filled in silently.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field

import pandas as pd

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


# --- helpers ---------------------------------------------------------------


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


def build_company(
    ticker: str,
    info: dict,
    cashflow: pd.DataFrame | None,
    financials: pd.DataFrame | None,
) -> CompanyData:
    """Clean raw Yahoo data into a CompanyData. No internet here."""
    notes: list[str] = []
    info = info or {}

    # Price: no price usually means Yahoo doesn't know the ticker.
    price = info.get("currentPrice") or info.get("regularMarketPrice")
    if not _is_number(price):
        raise CompanyDataError(
            f"No price found for '{ticker}'. Check the ticker symbol "
            f"(e.g. AAPL, MSFT, or VOD.L for London)."
        )

    # Shares outstanding
    shares = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")
    market_cap = info.get("marketCap")
    if not _is_number(shares) and _is_number(market_cap):
        shares = market_cap / price
        notes.append("Shares outstanding missing -> estimated as market cap / price.")
    if not _is_number(shares) or shares <= 0:
        raise CompanyDataError(f"No shares-outstanding data for '{ticker}'.")
    if not _is_number(market_cap):
        market_cap = shares * price

    # Free cash flow history
    fcf = _row(cashflow, "Free Cash Flow")
    if fcf.empty:
        ocf = _row(cashflow, "Operating Cash Flow")
        capex = _row(cashflow, "Capital Expenditure")  # Yahoo reports capex as negative
        fcf = (ocf + capex).dropna()
        if not fcf.empty:
            notes.append("No 'Free Cash Flow' row -> computed as operating cash flow + capex.")
    if fcf.empty:
        raise CompanyDataError(f"No cash-flow statement data for '{ticker}'.")

    # Debt, cash, beta
    debt = info.get("totalDebt")
    if not _is_number(debt):
        debt = 0.0
        notes.append("Total debt missing -> assumed 0.")
    cash = info.get("totalCash")
    if not _is_number(cash):
        cash = 0.0
        notes.append("Total cash missing -> assumed 0.")
    beta = info.get("beta")
    if not _is_number(beta):
        beta = DEFAULT_BETA
        notes.append(f"Beta missing -> default {DEFAULT_BETA}.")

    # Effective tax rate
    tax_rate = _latest(financials, "Tax Rate For Calcs")
    if tax_rate is None or not 0 <= tax_rate < 0.5:
        provision = _latest(financials, "Tax Provision")
        pretax = _latest(financials, "Pretax Income")
        if provision is not None and pretax and pretax > 0 and 0 <= provision / pretax < 0.5:
            tax_rate = provision / pretax
            notes.append("Tax rate computed as tax provision / pre-tax income.")
        else:
            tax_rate = DEFAULT_TAX_RATE
            notes.append(f"Tax rate unavailable -> default {DEFAULT_TAX_RATE:.0%}.")

    # Pre-tax cost of debt = interest expense / total debt
    interest_row = _row(financials, "Interest Expense")
    interest = float(interest_row.iloc[-1]) if not interest_row.empty else None
    lo, hi = COST_OF_DEBT_RANGE
    if interest is not None and debt > 0 and lo <= abs(interest) / debt <= hi:
        cost_of_debt = abs(interest) / debt
        newest_year = max(financials.columns)
        if interest_row.index[-1] != newest_year:
            notes.append(
                f"Latest interest expense is from {interest_row.index[-1].date()} "
                f"(newer years not reported) -> cost of debt may be stale."
            )
    else:
        cost_of_debt = DEFAULT_COST_OF_DEBT
        if debt > 0:
            notes.append(
                f"Cost of debt not computable from interest/debt -> default {DEFAULT_COST_OF_DEBT:.1%}."
            )

    # Currency mismatch check (e.g. foreign companies listed in the US)
    currency = info.get("currency") or "?"
    fin_currency = info.get("financialCurrency")
    if fin_currency and fin_currency != currency:
        notes.append(
            f"WARNING: statements are in {fin_currency} but the price is in {currency}. "
            f"Per-share value is NOT comparable to the price without conversion."
        )

    return CompanyData(
        ticker=ticker.upper(),
        name=info.get("longName") or info.get("shortName") or ticker.upper(),
        currency=currency,
        price=float(price),
        market_cap=float(market_cap),
        shares=float(shares),
        total_debt=float(debt),
        total_cash=float(cash),
        beta=float(beta),
        tax_rate=float(tax_rate),
        pre_tax_cost_of_debt=float(cost_of_debt),
        fcf_history=[float(v) for v in fcf.values],
        fcf_years=[str(d.date()) if hasattr(d, "date") else str(d) for d in fcf.index],
        notes=notes,
    )


# --- the internet part -----------------------------------------------------


def fetch_company(ticker: str) -> CompanyData:
    """Download a company's data from Yahoo Finance and clean it."""
    import yfinance as yf  # imported here so offline tests never need it

    if os.environ.get("VERCEL"):  # serverless: only /tmp is writable
        yf.set_tz_cache_location("/tmp/py-yfinance")

    t = yf.Ticker(ticker)
    try:
        info = t.info
        cashflow = t.cashflow
        financials = t.financials
    except Exception as e:  # network errors, Yahoo hiccups, unknown tickers
        raise CompanyDataError(f"Couldn't download data for '{ticker}': {e}") from e
    return build_company(ticker, info, cashflow, financials)
