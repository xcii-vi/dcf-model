"""Offline tests for the full pipeline in valuation.py (fake company, no internet)."""

import pytest

from data import CompanyData
from valuation import choose_base_fcf, value_company


def fake_company(**overrides) -> CompanyData:
    """The $20/share worked example from test_dcf.py, as a 'company'."""
    base = dict(
        ticker="FAKE", name="Fake Corp", currency="USD",
        price=25.0, market_cap=1_250.0, shares=50.0,
        total_debt=300.0, total_cash=100.0, beta=1.2,
        tax_rate=0.20, pre_tax_cost_of_debt=0.05,
        fcf_history=[80.0, 90.0, 100.0], fcf_years=["2024", "2025", "2026"],
    )
    return CompanyData(**{**base, **overrides})


def test_full_pipeline_hand_checked():
    # 1-year forecast keeps it calculator-friendly (no fade):
    # FCF 100 -> 110 in year 1 ; TV = 110 / 0.10 = 1100 at year 1
    # EV = (110 + 1100) / 1.1 = 1100 ; equity = 1100 - 300 + 100 = 900 ; / 50 = $18
    v = value_company(fake_company(), terminal_growth=0.0, years=1,
                      wacc_override=0.10, growth_override=0.10)
    assert v.fcfs == pytest.approx([110])
    assert v.ev["enterprise_value"] == pytest.approx(1100)
    assert v.price_per_share == pytest.approx(18)
    assert v.upside == pytest.approx(18 / 25 - 1)
    # Grid middle cell must equal the headline number
    assert v.grid.loc[v.rate, 0.0] == pytest.approx(v.price_per_share)


def test_wacc_built_from_capm_when_not_overridden():
    v = value_company(fake_company(), risk_free=0.04, equity_risk_premium=0.05)
    # ke = 4% + 1.2*5% = 10% ; kd = 5%*(1-20%) = 4% ; E/D = 1250/300
    expected = (1250 / 1550) * 0.10 + (300 / 1550) * 0.04
    assert v.rate == pytest.approx(expected)
    assert v.wacc_parts["cost_of_equity"] == pytest.approx(0.10)


def test_choose_base_fcf():
    assert choose_base_fcf([80, 90, 100, 130], "latest") == (130, "latest fiscal year")
    assert choose_base_fcf([80, 90, 100, 130], "avg3")[0] == pytest.approx(320 / 3)


def test_negative_fcf_warns():
    v = value_company(fake_company(fcf_history=[-50.0, -20.0, 10.0, -5.0],
                                   fcf_years=["a", "b", "c", "d"]),
                      wacc_override=0.10)
    assert any("negative" in w for w in v.warnings)


def test_high_terminal_value_share_warns():
    v = value_company(fake_company(), wacc_override=0.06, terminal_growth=0.04)
    assert v.ev["tv_share"] > 0.75
    assert any("Terminal value is" in w for w in v.warnings)


def test_rate_not_above_growth_raises():
    with pytest.raises(ValueError):
        value_company(fake_company(), wacc_override=0.02, terminal_growth=0.03)


def test_reverse_dcf_reproduces_market_price():
    """Feeding the market-implied growth back in must give back the share price."""
    v = value_company(fake_company(price=40.0), wacc_override=0.10)
    assert v.market_implied_growth is not None
    v2 = value_company(fake_company(price=40.0), wacc_override=0.10,
                       growth_override=v.market_implied_growth)
    assert v2.price_per_share == pytest.approx(40.0, rel=1e-4)


def test_choose_base_fcf_conservative_picks_the_lower():
    assert choose_base_fcf([80, 90, 100, 130], "conservative")[0] == pytest.approx(320 / 3)  # avg < latest
    assert choose_base_fcf([150, 140, 100], "conservative")[0] == pytest.approx(100)         # latest < avg


def test_choose_base_fcf_rejects_unknown_method():
    with pytest.raises(ValueError):
        choose_base_fcf([100], "median")
