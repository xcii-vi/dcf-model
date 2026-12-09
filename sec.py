"""Official financial statements from the SEC's EDGAR API (US-listed companies).

Every US public company files its 10-K (annual) and 10-Q (quarterly) reports
with the SEC in a machine-readable format (XBRL). The SEC publishes all of it
for free at data.sec.gov. These are the exact figures from the filings, not a
third party's copy.

Two parts, like data.py:
- parse_company_facts(facts): pure logic, turns the SEC's JSON into the numbers
  a DCF needs. No internet, so it is tested offline.
- fetch_sec(ticker): finds the company's SEC ID (CIK), downloads its facts, parses.

The SEC's fair-access rule: every request must carry a User-Agent naming who you
are plus a contact email. We read it from the SEC_USER_AGENT setting (a Vercel
environment variable, or a local .env file), so no email lives in the code.
"""

from __future__ import annotations

import datetime as dt
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
HISTORY_YEARS = 4            # same depth as Yahoo, so growth estimates stay comparable
MAX_FILING_AGE_DAYS = 550    # newest annual report older than ~18 months -> don't trust it

# XBRL "concepts" (line-item names). Companies pick different names for the same
# thing, so each item lists the alternatives in order of preference.
OPERATING_CASH_FLOW = [
    "NetCashProvidedByUsedInOperatingActivities",
    "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
]
CAPEX = [
    "PaymentsToAcquirePropertyPlantAndEquipment",
    "PaymentsToAcquireProductiveAssets",
    "PaymentsForCapitalImprovements",
]
CASH = [
    "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
]
SHORT_TERM_INVESTMENTS = [
    "MarketableSecuritiesCurrent",
    "ShortTermInvestments",
    "DebtSecuritiesCurrent",          # Nvidia's name for it
    "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
]
DEBT_NONCURRENT = ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"]
DEBT_CURRENT_TOTAL = ["DebtCurrent"]  # some firms report all short-term debt in one line
DEBT_CURRENT_PARTS = [
    ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    ["CommercialPaper"],
    ["ShortTermBorrowings"],
]
DEBT_TOTAL = ["LongTermDebt"]  # includes the current portion of long-term debt
INTEREST = ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt"]
TAX = ["IncomeTaxExpenseBenefit"]
PRETAX = [
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
]

ANNUAL_FORMS = {"10-K", "10-K/A"}
BALANCE_FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A"}


class SecUnavailable(Exception):
    """SEC data can't be used for this ticker. `warn` = the user should hear about it."""

    def __init__(self, reason: str, warn: bool = False):
        super().__init__(reason)
        self.warn = warn


@dataclass
class SecFinancials:
    cik: int
    name: str
    fcf_history: list[float]        # oldest -> newest, US dollars
    fcf_years: list[str]            # fiscal year-end dates
    cash: float | None              # cash + short-term investments
    debt: float | None
    balance_date: str | None        # date of the balance sheet used for cash and debt
    shares: float | None
    shares_date: str | None
    tax_rate: float | None
    interest_expense: float | None
    interest_year: str | None
    notes: list[str] = field(default_factory=list)


# --- reading the SEC's JSON (pure) ---------------------------------------------


def _facts(facts: dict, concept: str, taxonomy: str = "us-gaap", unit: str = "USD") -> list[dict]:
    return facts.get("facts", {}).get(taxonomy, {}).get(concept, {}).get("units", {}).get(unit, [])


def _days(start: str, end: str) -> int:
    return (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days


def _by_end_date(entries: list[dict]) -> dict[str, float]:
    """{period end: value}. If a number was restated, the latest filing wins."""
    best: dict[str, dict] = {}
    for e in entries:
        prev = best.get(e["end"])
        if prev is None or e["filed"] > prev["filed"]:
            best[e["end"]] = e
    return {end: float(e["val"]) for end, e in best.items()}


def annual_series(facts: dict, concepts: list[str]) -> dict[str, float]:
    """Full-year values (from 10-Ks) by fiscal year-end, merged across concepts.

    Companies sometimes switch concept names (Nvidia's capex moved from
    PaymentsToAcquirePropertyPlantAndEquipment to PaymentsToAcquireProductiveAssets),
    so the concept with the newest data fills each year first and the others fill the gaps.
    """
    per_concept = []
    for c in concepts:
        rows = [e for e in _facts(facts, c)
                if e.get("form") in ANNUAL_FORMS and "start" in e
                and 350 <= _days(e["start"], e["end"]) <= 380]   # a full year (52/53 weeks)
        if rows:
            per_concept.append(_by_end_date(rows))
    per_concept.sort(key=lambda s: max(s), reverse=True)
    merged: dict[str, float] = {}
    for series in per_concept:
        for end, val in series.items():
            merged.setdefault(end, val)
    return dict(sorted(merged.items()))


def balance_values(facts: dict, concepts: list[str]) -> dict[str, float]:
    """Point-in-time values (balance sheet) from 10-Ks and 10-Qs, by date, first concept wins."""
    merged: dict[str, float] = {}
    for c in concepts:
        rows = [e for e in _facts(facts, c) if e.get("form") in BALANCE_FORMS and "start" not in e]
        for end, val in _by_end_date(rows).items():
            merged.setdefault(end, val)
    return merged


def _total_debt(facts: dict, date: str) -> float | None:
    """Debt on one balance-sheet date = long-term part + short-term part."""
    def at(concepts):
        return balance_values(facts, concepts).get(date)

    short_parts = [at(group) for group in DEBT_CURRENT_PARTS]
    noncurrent = at(DEBT_NONCURRENT)
    if noncurrent is not None:
        current = at(DEBT_CURRENT_TOTAL)
        if current is None:
            current = sum(p for p in short_parts if p is not None)
        return noncurrent + current
    total_long = at(DEBT_TOTAL)  # already includes the current portion of long-term debt
    if total_long is not None:
        return total_long + sum(p for p in short_parts[1:] if p is not None)
    return None


def _latest_shares(facts: dict, today: dt.date) -> tuple[float | None, str | None]:
    """Shares outstanding from the cover page of the newest 10-K/10-Q."""
    rows = [e for e in _facts(facts, "EntityCommonStockSharesOutstanding", "dei", "shares")]
    if not rows:
        return None, None  # e.g. companies with several share classes (Alphabet)
    newest = max(e["end"] for e in rows)
    same_day = {e["val"] for e in rows if e["end"] == newest}
    if len(same_day) != 1 or (today - dt.date.fromisoformat(newest)).days > 400:
        return None, None  # ambiguous (several classes) or stale
    return float(same_day.pop()), newest


def parse_company_facts(facts: dict, today: dt.date | None = None) -> SecFinancials:
    """Turn the SEC's companyfacts JSON into DCF inputs. No internet here."""
    today = today or dt.date.today()
    notes: list[str] = []

    # Free cash flow = operating cash flow - capital expenditure, per fiscal year
    ocf = annual_series(facts, OPERATING_CASH_FLOW)
    capex = annual_series(facts, CAPEX)
    years = [y for y in ocf if y in capex][-HISTORY_YEARS:]
    if not years:
        raise SecUnavailable("no operating cash flow / capex in the SEC filings")
    if (today - dt.date.fromisoformat(years[-1])).days > MAX_FILING_AGE_DAYS:
        raise SecUnavailable(f"newest SEC annual cash flow is from {years[-1]}")
    fcf = [ocf[y] - capex[y] for y in years]

    # Cash, short-term investments and debt, all from the same (newest) balance sheet
    cash_series = balance_values(facts, CASH)
    cash = debt = balance_date = None
    if cash_series:
        balance_date = max(cash_series)
        investments = balance_values(facts, SHORT_TERM_INVESTMENTS).get(balance_date, 0.0)
        cash = cash_series[balance_date] + investments
        debt = _total_debt(facts, balance_date)

    # Effective tax rate (newest year with both numbers)
    tax_rate = None
    tax, pretax = annual_series(facts, TAX), annual_series(facts, PRETAX)
    common = [y for y in tax if y in pretax and pretax[y] > 0]
    if common:
        rate = tax[common[-1]] / pretax[common[-1]]
        tax_rate = rate if 0 <= rate < 0.5 else None

    # Interest expense (for the cost of debt)
    interest = annual_series(facts, INTEREST)
    interest_year = max(interest) if interest else None
    if interest_year and interest_year != years[-1]:
        notes.append(f"Latest interest expense in SEC filings is from {interest_year} "
                     f"(newer years not reported) -> cost of debt may be stale.")

    shares, shares_date = _latest_shares(facts, today)

    return SecFinancials(
        cik=int(facts.get("cik", 0)),
        name=facts.get("entityName", ""),
        fcf_history=fcf,
        fcf_years=years,
        cash=cash,
        debt=debt,
        balance_date=balance_date,
        shares=shares,
        shares_date=shares_date,
        tax_rate=tax_rate,
        interest_expense=interest[interest_year] if interest_year else None,
        interest_year=interest_year,
        notes=notes,
    )


# --- the internet part -------------------------------------------------------------


def user_agent() -> str | None:
    """SEC_USER_AGENT from the environment, or from a local .env file (never committed)."""
    if os.environ.get("SEC_USER_AGENT"):
        return os.environ["SEC_USER_AGENT"].strip()
    env_file = Path(__file__).resolve().parent / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "SEC_USER_AGENT" and value.strip():
                return value.strip().strip('"').strip("'")
    return None


_ticker_map: dict[str, tuple[int, str]] = {}
_ticker_map_time = 0.0
_lock = threading.Lock()


def _get_json(url: str, agent: str) -> dict:
    import requests  # installed with yfinance

    try:
        r = requests.get(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip, deflate"},
                         timeout=15)
    except requests.RequestException as e:
        raise SecUnavailable(f"SEC unreachable: {e.__class__.__name__}", warn=True) from e
    if r.status_code == 403:
        raise SecUnavailable("SEC refused the request (check SEC_USER_AGENT has a name and email)",
                             warn=True)
    if r.status_code == 404:
        raise SecUnavailable("no SEC financial data for this company")
    if r.status_code != 200:
        raise SecUnavailable(f"SEC returned HTTP {r.status_code}", warn=True)
    return r.json()


def lookup_cik(ticker: str, agent: str) -> tuple[int, str]:
    """Ticker -> (CIK, company name), using the SEC's own list (refreshed daily)."""
    global _ticker_map_time
    with _lock:
        if not _ticker_map or time.time() - _ticker_map_time > 24 * 3600:
            raw = _get_json(TICKERS_URL, agent)
            _ticker_map.clear()
            for row in raw.values():
                _ticker_map[row["ticker"].upper()] = (int(row["cik_str"]), row["title"])
            _ticker_map_time = time.time()
    hit = _ticker_map.get(ticker.upper())
    if hit is None:
        raise SecUnavailable("not a US SEC filer")
    return hit


def fetch_sec(ticker: str) -> SecFinancials:
    """Download and parse a company's official SEC financials."""
    agent = user_agent()
    if not agent:
        raise SecUnavailable("SEC_USER_AGENT is not set", warn=True)
    cik, _ = lookup_cik(ticker, agent)
    return parse_company_facts(_get_json(FACTS_URL.format(cik=cik), agent))
