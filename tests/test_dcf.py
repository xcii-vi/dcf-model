"""Hand-checked tests for dcf.py.

Worked example used throughout (check it on a calculator):
    FCF today = 100, growth 10% for 2 years -> 110, 121
    PV at 10%: 110/1.1 + 121/1.21 = 100 + 100 = 200
    Terminal value (g=0%): 121 / 0.10 = 1210 at year 2 -> 1210/1.21 = 1000 today
    EV = 200 + 1000 = 1200; minus debt 300, plus cash 100 -> equity 1000
    1000 / 50 shares = $20.00 per share
"""

import math

import pytest

from dcf import (
    dcf_price,
    discount_factor,
    enterprise_value,
    equity_value,
    growth_path,
    historical_cagr,
    implied_growth,
    present_value,
    project_fcf,
    sensitivity_table,
    suggest_growth,
    terminal_value,
    value_per_share,
)


def test_project_fcf_compounds_growth():
    assert project_fcf(100, [0.10, 0.10]) == pytest.approx([110, 121])


def test_project_fcf_handles_changing_growth():
    # 100 -> +20% = 120 -> -50% = 60
    assert project_fcf(100, [0.20, -0.50]) == pytest.approx([120, 60])


def test_discount_factor():
    assert discount_factor(0.10, 1) == pytest.approx(1 / 1.1)
    assert discount_factor(0.10, 2) == pytest.approx(1 / 1.21)
    assert discount_factor(0.10, 0) == 1  # money today is worth itself


def test_present_value():
    assert present_value([110, 121], 0.10) == pytest.approx(200)


def test_terminal_value_gordon_growth():
    # 100 * 1.02 / (0.10 - 0.02) = 102 / 0.08 = 1275
    assert terminal_value(100, 0.10, 0.02) == pytest.approx(1275)


@pytest.mark.parametrize("rate, g", [(0.03, 0.03), (0.02, 0.03)])
def test_terminal_value_refuses_rate_not_above_growth(rate, g):
    with pytest.raises(ValueError, match="must be greater than terminal growth"):
        terminal_value(100, rate, g)


def test_enterprise_value_breakdown():
    result = enterprise_value([110, 121], rate=0.10, terminal_growth=0.0)
    assert result["pv_fcfs"] == pytest.approx(200)
    assert result["terminal_value"] == pytest.approx(1210)
    assert result["pv_terminal_value"] == pytest.approx(1000)
    assert result["enterprise_value"] == pytest.approx(1200)
    assert result["tv_share"] == pytest.approx(1000 / 1200)


def test_equity_and_per_share():
    assert equity_value(1200, debt=300, cash=100) == pytest.approx(1000)
    assert value_per_share(1000, 50) == pytest.approx(20)


def test_value_per_share_rejects_zero_shares():
    with pytest.raises(ValueError):
        value_per_share(1000, 0)


def test_dcf_price_full_chain():
    price = dcf_price(100, [0.10, 0.10], rate=0.10, terminal_growth=0.0,
                      debt=300, cash=100, shares=50)
    assert price == pytest.approx(20)


def test_sensitivity_table():
    table = sensitivity_table(
        100, [0.10, 0.10],
        rates=[0.08, 0.10, 0.12],
        terminal_growths=[0.0, 0.02, 0.10],
        debt=300, cash=100, shares=50,
    )
    assert table.shape == (3, 3)
    # Same inputs as the worked example -> $20
    assert table.loc[0.10, 0.0] == pytest.approx(20)
    # rate <= growth is undefined -> left blank (NaN)
    assert math.isnan(table.loc[0.10, 0.10])
    assert math.isnan(table.loc[0.08, 0.10])
    # Core DCF intuition: higher discount rate -> lower price
    col = table[0.02]
    assert col[0.08] > col[0.10] > col[0.12]


# --- Growth assumptions ---------------------------------------------------


def test_historical_cagr():
    assert historical_cagr([100, 110, 121]) == pytest.approx(0.10)


def test_historical_cagr_apple_like():
    # Apple FCF FY2023 -> FY2026 (in $bn): 99.6 -> 136.1 over 3 years ~ 11%
    assert historical_cagr([99.6, 108.8, 98.8, 136.1]) == pytest.approx(0.1095, abs=1e-3)


@pytest.mark.parametrize("history", [[100], [-50, 100], [100, -20], [0, 100]])
def test_historical_cagr_undefined_cases(history):
    assert historical_cagr(history) is None


def test_suggest_growth_clamps_high_and_low():
    assert suggest_growth([100, 200])[0] == pytest.approx(0.15)   # +100%/yr capped
    assert suggest_growth([100, 80])[0] == pytest.approx(0.0)     # -20%/yr floored
    assert suggest_growth([-10, 50]) == (0.05, "history unusable for CAGR -> default 5.0%")


def test_growth_path_fades_toward_terminal():
    assert growth_path(0.11, 0.03, 5) == pytest.approx([0.11, 0.094, 0.078, 0.062, 0.046])
    assert growth_path(0.05, 0.05, 3) == pytest.approx([0.05, 0.05, 0.05])


# --- Reverse DCF ----------------------------------------------------------

REVERSE_ARGS = dict(base_fcf=100, rate=0.10, terminal_growth=0.02, years=5,
                    debt=300, cash=100, shares=50)


@pytest.mark.parametrize("true_growth", [0.0, 0.08, 0.25, -0.05])
def test_implied_growth_recovers_the_input(true_growth):
    """Price a company at a known growth, then solve backwards: same growth."""
    a = REVERSE_ARGS
    price = dcf_price(a["base_fcf"], growth_path(true_growth, a["terminal_growth"], a["years"]),
                      a["rate"], a["terminal_growth"], a["debt"], a["cash"], a["shares"])
    assert implied_growth(price, **a) == pytest.approx(true_growth, abs=1e-5)


def test_implied_growth_unreachable_price_returns_none():
    assert implied_growth(1_000_000, **REVERSE_ARGS) is None   # needs > +100% growth


def test_implied_growth_negative_fcf_returns_none():
    assert implied_growth(20, **{**REVERSE_ARGS, "base_fcf": -100}) is None
