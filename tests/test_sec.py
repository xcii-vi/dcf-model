"""Offline tests for sec.py using a small fake SEC 'companyfacts' JSON (no internet)."""

import datetime as dt

import pytest

from sec import SecUnavailable, annual_series, parse_company_facts

TODAY = dt.date(2026, 12, 1)


def year(end, val, start=None, filed="2026-11-01", form="10-K"):
    start = start or f"{int(end[:4]) - 1}{end[4:]}"
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed}


def point(end, val, form="10-Q", filed="2026-11-01"):
    return {"end": end, "val": val, "form": form, "filed": filed}


def usd(*rows):
    return {"units": {"USD": list(rows)}}


def fake_facts(**overrides):
    gaap = {
        "NetCashProvidedByUsedInOperatingActivities": usd(
            year("2024-09-30", 500), year("2025-09-30", 600), year("2026-09-30", 700),
            # a quarter (90 days) must be ignored
            {"start": "2026-07-01", "end": "2026-09-30", "val": 999, "form": "10-K", "filed": "2026-11-01"}),
        # capex concept switched names in 2026 (like Nvidia)
        "PaymentsToAcquirePropertyPlantAndEquipment": usd(year("2024-09-30", 100), year("2025-09-30", 100)),
        "PaymentsToAcquireProductiveAssets": usd(year("2026-09-30", 150)),
        "CashAndCashEquivalentsAtCarryingValue": usd(point("2026-06-30", 50), point("2026-09-30", 80, "10-K")),
        "MarketableSecuritiesCurrent": usd(point("2026-09-30", 20, "10-K")),
        "LongTermDebtNoncurrent": usd(point("2026-09-30", 900, "10-K")),
        "LongTermDebtCurrent": usd(point("2026-09-30", 60, "10-K")),
        "CommercialPaper": usd(point("2026-09-30", 40, "10-K")),
        "IncomeTaxExpenseBenefit": usd(year("2026-09-30", 200)),
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            usd(year("2026-09-30", 1000)),
        "InterestExpense": usd(year("2026-09-30", 45)),
    }
    gaap.update(overrides)
    return {"cik": 123, "entityName": "Fake Corp", "facts": {
        "us-gaap": {k: v for k, v in gaap.items() if v is not None},
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            {"end": "2026-10-20", "val": 1000, "form": "10-K", "filed": "2026-11-01"}]}}},
    }}


def test_parses_a_clean_filer():
    s = parse_company_facts(fake_facts(), today=TODAY)
    assert s.fcf_years == ["2024-09-30", "2025-09-30", "2026-09-30"]
    assert s.fcf_history == [400, 500, 550]          # OCF - capex, capex merged across names
    assert s.balance_date == "2026-09-30"           # newest balance sheet
    assert s.cash == 100                             # 80 cash + 20 marketable securities
    assert s.debt == 1000                            # 900 long-term + 60 current + 40 commercial paper
    assert s.tax_rate == pytest.approx(0.20)
    assert s.interest_expense == 45 and s.interest_year == "2026-09-30"
    assert s.shares == 1000 and s.notes == []


def test_restated_number_uses_latest_filing():
    facts = {"facts": {"us-gaap": {"X": usd(year("2026-09-30", 1, filed="2026-11-01"),
                                            year("2026-09-30", 2, filed="2027-01-15"))}}}
    assert annual_series(facts, ["X"]) == {"2026-09-30": 2}


def test_debt_current_total_is_not_double_counted():
    s = parse_company_facts(fake_facts(DebtCurrent=usd(point("2026-09-30", 70, "10-K"))), today=TODAY)
    assert s.debt == 970                             # 900 + 70 (replaces 60 + 40)


def test_stale_interest_is_flagged():
    s = parse_company_facts(fake_facts(InterestExpense=usd(year("2024-09-30", 30))), today=TODAY)
    assert s.interest_year == "2024-09-30"
    assert "stale" in s.notes[0]


def test_old_filings_are_rejected():
    with pytest.raises(SecUnavailable):
        parse_company_facts(fake_facts(), today=dt.date(2029, 1, 1))


def test_no_cash_flow_is_rejected():
    with pytest.raises(SecUnavailable):
        parse_company_facts(fake_facts(NetCashProvidedByUsedInOperatingActivities=None), today=TODAY)
