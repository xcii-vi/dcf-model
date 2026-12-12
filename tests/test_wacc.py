"""Hand-checked tests for wacc.py.

Worked example (check it on a calculator):
    Cost of equity = 4% + 1.2 x 5% = 10%
    After-tax cost of debt = 5% x (1 - 20%) = 4%
    Weights: equity 800, debt 200 -> 80% / 20%
    WACC = 0.8 x 10% + 0.2 x 4% = 8% + 0.8% = 8.8%
"""

import pytest

from dcf import dcf_price
from wacc import adjusted_beta
from wacc import (
    after_tax_cost_of_debt,
    build_wacc,
    capital_weights,
    cost_of_equity,
    wacc,
)


def test_cost_of_equity_capm():
    assert cost_of_equity(0.04, 1.2, 0.05) == pytest.approx(0.10)


def test_cost_of_equity_zero_beta_is_risk_free():
    assert cost_of_equity(0.04, 0.0, 0.05) == pytest.approx(0.04)


def test_after_tax_cost_of_debt():
    assert after_tax_cost_of_debt(0.05, 0.20) == pytest.approx(0.04)


@pytest.mark.parametrize("bad_tax", [-0.1, 1.0, 1.2])
def test_after_tax_cost_of_debt_rejects_bad_tax(bad_tax):
    with pytest.raises(ValueError):
        after_tax_cost_of_debt(0.05, bad_tax)


def test_capital_weights():
    assert capital_weights(800, 200) == pytest.approx((0.8, 0.2))


def test_capital_weights_rejects_nonpositive_equity():
    with pytest.raises(ValueError):
        capital_weights(0, 200)


def test_wacc_worked_example():
    assert wacc(800, 200, 0.10, 0.04) == pytest.approx(0.088)


def test_wacc_no_debt_equals_cost_of_equity():
    assert wacc(1000, 0, 0.10, 0.04) == pytest.approx(0.10)


def test_build_wacc_returns_every_step():
    result = build_wacc(
        risk_free=0.04, beta=1.2, equity_risk_premium=0.05,
        pre_tax_cost_of_debt=0.05, tax_rate=0.20,
        equity_value=800, debt_value=200,
    )
    assert result["cost_of_equity"] == pytest.approx(0.10)
    assert result["after_tax_cost_of_debt"] == pytest.approx(0.04)
    assert result["weight_equity"] == pytest.approx(0.8)
    assert result["weight_debt"] == pytest.approx(0.2)
    assert result["wacc"] == pytest.approx(0.088)


def test_wacc_plugs_into_dcf():
    """The built WACC gives the same price as typing 8.8% by hand."""
    rate = build_wacc(0.04, 1.2, 0.05, 0.05, 0.20, 800, 200)["wacc"]
    args = dict(base_fcf=100, growth_rates=[0.05] * 5, terminal_growth=0.02,
                debt=200, cash=50, shares=10)
    assert dcf_price(rate=rate, **args) == pytest.approx(dcf_price(rate=0.088, **args))


def test_adjusted_beta_pulls_toward_one():
    # 2/3 x 0.4 + 1/3 x 1.0 = 0.6 ; 2/3 x 1.9 + 1/3 = 1.6 ; a beta of 1 stays 1
    assert adjusted_beta(0.4) == pytest.approx(0.6)
    assert adjusted_beta(1.9) == pytest.approx(1.6)
    assert adjusted_beta(1.0) == pytest.approx(1.0)
