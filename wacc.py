"""Discount rate math: CAPM cost of equity -> WACC.

Pure functions, numbers in -> numbers out. No internet.
Rates are decimals: 4% = 0.04.
"""

from __future__ import annotations


BLUME_WEIGHT = 2 / 3  # weight on the measured beta; the rest goes to the market's 1.0


def adjusted_beta(raw_beta: float) -> float:
    """Blume adjustment (what Bloomberg shows): measured betas drift toward 1.0.

    adjusted_beta(0.4) -> 2/3 * 0.4 + 1/3 * 1.0 = 0.6
    adjusted_beta(1.9) -> 2/3 * 1.9 + 1/3 * 1.0 = 1.6
    """
    return BLUME_WEIGHT * raw_beta + (1 - BLUME_WEIGHT) * 1.0


def cost_of_equity(risk_free: float, beta: float, equity_risk_premium: float) -> float:
    """CAPM: the return shareholders demand for owning this stock.

    cost_of_equity(0.04, 1.2, 0.05) -> 0.04 + 1.2 * 0.05 = 0.10
    """
    return risk_free + beta * equity_risk_premium


def after_tax_cost_of_debt(pre_tax_cost_of_debt: float, tax_rate: float) -> float:
    """Interest is tax-deductible, so debt really costs kd * (1 - tax rate).

    after_tax_cost_of_debt(0.05, 0.20) -> 0.04
    """
    if not 0 <= tax_rate < 1:
        raise ValueError(f"Tax rate must be between 0% and 100%, got {tax_rate:.2%}")
    return pre_tax_cost_of_debt * (1 - tax_rate)


def capital_weights(equity_value: float, debt_value: float) -> tuple[float, float]:
    """Share of the company funded by equity vs debt: (E/(E+D), D/(E+D)).

    Use MARKET values where possible (market cap for equity).
    """
    if equity_value <= 0:
        raise ValueError(f"Equity value must be positive, got {equity_value}")
    if debt_value < 0:
        raise ValueError(f"Debt can't be negative, got {debt_value}")
    total = equity_value + debt_value
    return equity_value / total, debt_value / total


def wacc(
    equity_value: float,
    debt_value: float,
    cost_of_equity: float,
    after_tax_cost_of_debt: float,
) -> float:
    """Weighted Average Cost of Capital: the blended return all investors require."""
    w_e, w_d = capital_weights(equity_value, debt_value)
    return w_e * cost_of_equity + w_d * after_tax_cost_of_debt


def build_wacc(
    risk_free: float,
    beta: float,
    equity_risk_premium: float,
    pre_tax_cost_of_debt: float,
    tax_rate: float,
    equity_value: float,
    debt_value: float,
) -> dict:
    """The whole chain in one call, returning every step so it can be shown.

    Returns a dict with cost_of_equity, after_tax_cost_of_debt,
    weight_equity, weight_debt and wacc.
    """
    ke = cost_of_equity(risk_free, beta, equity_risk_premium)
    kd = after_tax_cost_of_debt(pre_tax_cost_of_debt, tax_rate)
    w_e, w_d = capital_weights(equity_value, debt_value)
    return {
        "cost_of_equity": ke,
        "after_tax_cost_of_debt": kd,
        "weight_equity": w_e,
        "weight_debt": w_d,
        "wacc": w_e * ke + w_d * kd,
    }
