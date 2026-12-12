"""The valuation brain: one company + assumptions -> a full Valuation result.

It prints nothing and never touches the internet; you hand it a CompanyData.
The terminal (main.py), the scenarios, the Excel export and a future web app
all reuse it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from data import CompanyData
from dcf import (
    enterprise_value,
    equity_value,
    growth_path,
    implied_growth,
    project_fcf,
    sensitivity_table,
    suggest_growth,
    value_per_share,
)
from wacc import adjusted_beta, build_wacc

TV_SHARE_WARNING = 0.75
GRID_MIN_SPREAD = 0.01  # sensitivity cells need WACC at least 1 pt above g
GRID_RATE_STEPS = (-0.02, -0.01, 0.0, 0.01, 0.02)    # WACC rows around the base
GRID_G_STEPS = (-0.01, -0.005, 0.0, 0.005, 0.01)     # terminal-growth columns
BASE_METHODS = ("latest", "avg3", "conservative")


@dataclass
class Valuation:
    company: CompanyData
    base_fcf: float
    base_note: str
    growth_rates: list[float]
    growth_note: str
    wacc_parts: dict | None       # None when the user typed their own --wacc
    rate: float
    terminal_growth: float
    fcfs: list[float]
    ev: dict
    equity: float
    price_per_share: float
    upside: float
    grid: pd.DataFrame
    market_implied_growth: float | None  # reverse DCF; None = unreachable
    warnings: list[str] = field(default_factory=list)


def choose_base_fcf(history: list[float], method: str) -> tuple[float, str]:
    """Starting free cash flow.

    latest       : the most recent fiscal year
    avg3         : average of the last 3 years (smooths one-off swings)
    conservative : the LOWER of latest and avg3 (no credit for a peak year)
    """
    last3 = history[-3:]
    avg = sum(last3) / len(last3)
    if method == "avg3":
        return avg, f"average of last {len(last3)} years"
    if method == "conservative":
        if avg < history[-1]:
            return avg, f"conservative: {len(last3)}-yr average (below latest year)"
        return history[-1], "conservative: latest year (below 3-yr average)"
    if method != "latest":
        raise ValueError(f"Unknown base FCF method '{method}', use one of {BASE_METHODS}")
    return history[-1], "latest fiscal year"


def value_company(
    company: CompanyData,
    risk_free: float = 0.042,
    equity_risk_premium: float = 0.055,
    terminal_growth: float = 0.025,
    years: int = 10,
    wacc_override: float | None = None,
    growth_override: float | None = None,
    base: str = "latest",
    growth_note: str | None = None,
) -> Valuation:
    """Run the full DCF for one company. Prints nothing."""
    warnings = list(company.notes)

    base_fcf, base_note = choose_base_fcf(company.fcf_history, base)
    if base_fcf <= 0:
        warnings.append(
            "Base free cash flow is negative/zero: a DCF on cash-burning firms "
            "is not meaningful. Try --base avg3 or --growth, or use another method."
        )

    if growth_override is not None:
        start_g, note = growth_override, growth_note or "your --growth input"
    else:
        start_g, note = suggest_growth(company.fcf_history)
    rates = growth_path(start_g, terminal_growth, years)

    if wacc_override is not None:
        wacc_parts, rate = None, wacc_override
    else:
        beta = adjusted_beta(company.beta)
        # New borrowing never costs less than the government pays; old cheap
        # bonds (interest / debt) can understate today's cost of debt.
        kd = max(company.pre_tax_cost_of_debt, risk_free)
        if kd > company.pre_tax_cost_of_debt:
            warnings.append(
                f"Interest / debt is only {company.pre_tax_cost_of_debt:.2%} (older, cheaper bonds) "
                f"-> cost of debt raised to the risk-free rate, {risk_free:.2%}."
            )
        wacc_parts = build_wacc(
            risk_free=risk_free,
            beta=beta,
            equity_risk_premium=equity_risk_premium,
            pre_tax_cost_of_debt=kd,
            tax_rate=company.tax_rate,
            equity_value=company.market_cap,
            debt_value=company.total_debt,
        )
        wacc_parts.update(risk_free=risk_free, equity_risk_premium=equity_risk_premium,
                          raw_beta=company.beta, beta=beta,
                          interest_over_debt=company.pre_tax_cost_of_debt,
                          pre_tax_cost_of_debt=kd, tax_rate=company.tax_rate)
        rate = wacc_parts["wacc"]

    fcfs = project_fcf(base_fcf, rates)
    ev = enterprise_value(fcfs, rate, terminal_growth)  # raises if rate <= g
    equity = equity_value(ev["enterprise_value"], company.total_debt, company.total_cash)
    per_share = value_per_share(equity, company.shares)

    if ev["tv_share"] > TV_SHARE_WARNING:
        warnings.append(
            f"Terminal value is {ev['tv_share']:.0%} of enterprise value: the answer "
            f"depends mostly on what happens after year {years}."
        )

    grid_rates = [rate + d for d in GRID_RATE_STEPS]  # exact, so the middle row = base case
    grid_growths = [round(terminal_growth + d, 4) for d in GRID_G_STEPS]
    grid = sensitivity_table(
        base_fcf, rates, grid_rates, grid_growths,
        company.total_debt, company.total_cash, company.shares,
        # blank cells within 1 pt of g, but never the base case itself
        min_spread=min(GRID_MIN_SPREAD, rate - terminal_growth),
    )

    market_g = implied_growth(
        company.price, base_fcf, rate, terminal_growth, years,
        company.total_debt, company.total_cash, company.shares,
    )

    return Valuation(
        company=company, base_fcf=base_fcf, base_note=base_note,
        growth_rates=rates, growth_note=note, wacc_parts=wacc_parts,
        rate=rate, terminal_growth=terminal_growth, fcfs=fcfs, ev=ev,
        equity=equity, price_per_share=per_share,
        upside=per_share / company.price - 1, grid=grid,
        market_implied_growth=market_g, warnings=warnings,
    )
