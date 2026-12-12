"""Core DCF math: pure functions, numbers in -> numbers out.

No internet and no yfinance in this file. That keeps it easy to test by hand
and reusable with any data source.

Conventions:
- Rates are decimals: 10% = 0.10
- Year 1 is one year from today (end-of-year discounting)
"""

from __future__ import annotations

import pandas as pd


def project_fcf(base_fcf: float, growth_rates: list[float]) -> list[float]:
    """Grow today's free cash flow forward, one growth rate per year.

    project_fcf(100, [0.10, 0.10]) -> [110.0, 121.0]
    """
    fcfs = []
    current = base_fcf
    for g in growth_rates:
        current = current * (1 + g)
        fcfs.append(current)
    return fcfs


def discount_factor(rate: float, year: int) -> float:
    """How much $1 received in `year` years is worth today.

    discount_factor(0.10, 1) -> 0.909...  ($1 next year = ~91 cents today)
    """
    if rate <= -1:
        raise ValueError(f"Discount rate must be above -100%, got {rate:.2%}")
    return 1 / (1 + rate) ** year


def present_value(cash_flows: list[float], rate: float) -> float:
    """Sum of each cash flow translated into today's money.

    The first cash flow is year 1, the second is year 2, and so on.
    """
    return sum(
        cf * discount_factor(rate, year)
        for year, cf in enumerate(cash_flows, start=1)
    )


def terminal_value(last_fcf: float, rate: float, terminal_growth: float) -> float:
    """Value of every cash flow AFTER the forecast period (Gordon growth model).

    Assumes the cash flow grows at `terminal_growth` forever. The result is
    measured at the END of the forecast period, not today. Discount it
    afterwards (enterprise_value does this for you).
    """
    if rate <= terminal_growth:
        raise ValueError(
            f"Discount rate ({rate:.2%}) must be greater than terminal growth "
            f"({terminal_growth:.2%}), otherwise the value is infinite."
        )
    return last_fcf * (1 + terminal_growth) / (rate - terminal_growth)


def enterprise_value(fcfs: list[float], rate: float, terminal_growth: float) -> dict:
    """Value of the whole business today = PV of forecast FCFs + PV of terminal value.

    Returns a breakdown dict rather than a single number, so you can see how
    much of the value comes from the terminal value (`tv_share`).
    """
    if not fcfs:
        raise ValueError("Need at least one year of projected cash flows.")
    pv_fcfs = present_value(fcfs, rate)
    tv = terminal_value(fcfs[-1], rate, terminal_growth)
    pv_tv = tv * discount_factor(rate, len(fcfs))
    ev = pv_fcfs + pv_tv
    return {
        "pv_fcfs": pv_fcfs,
        "terminal_value": tv,
        "pv_terminal_value": pv_tv,
        "enterprise_value": ev,
        "tv_share": pv_tv / ev if ev else float("nan"),
    }


def equity_value(ev: float, debt: float, cash: float) -> float:
    """What belongs to shareholders: business value - what's owed to lenders + spare cash."""
    return ev - debt + cash


def value_per_share(equity: float, shares: float) -> float:
    """Intrinsic value of one share."""
    if shares <= 0:
        raise ValueError(f"Shares outstanding must be positive, got {shares}")
    return equity / shares


def dcf_price(
    base_fcf: float,
    growth_rates: list[float],
    rate: float,
    terminal_growth: float,
    debt: float,
    cash: float,
    shares: float,
) -> float:
    """The whole chain in one call: today's FCF -> intrinsic price per share."""
    fcfs = project_fcf(base_fcf, growth_rates)
    ev = enterprise_value(fcfs, rate, terminal_growth)["enterprise_value"]
    return value_per_share(equity_value(ev, debt, cash), shares)


def sensitivity_table(
    base_fcf: float,
    growth_rates: list[float],
    rates: list[float],
    terminal_growths: list[float],
    debt: float,
    cash: float,
    shares: float,
    min_spread: float = 0.0,
) -> pd.DataFrame:
    """Price per share for every (discount rate, terminal growth) pair.

    This is the Python version of Excel's Data Table. Rows are discount rates
    and columns are terminal growth rates. A cell is NaN (blank) when
    rate <= growth, because the model is undefined there, or when rate - growth
    is below min_spread, where TV = FCF / (rate - g) explodes into a
    meaningless number.
    """
    table = pd.DataFrame(index=rates, columns=terminal_growths, dtype=float)
    for r in rates:
        for g in terminal_growths:
            if r <= g or r - g < min_spread - 1e-12:
                continue  # stays NaN
            table.loc[r, g] = dcf_price(base_fcf, growth_rates, r, g, debt, cash, shares)
    table.index.name = "discount_rate"
    table.columns.name = "terminal_growth"
    return table


# --- Growth assumptions ----------------------------------------------------


def historical_cagr(history: list[float]) -> float | None:
    """Compound annual growth from the first to the last value (oldest -> newest).

    Returns None when CAGR is meaningless: fewer than 2 points, or a
    negative/zero start or end (you can't compound from a loss).
    historical_cagr([100, 121]) -> 0.21 ; historical_cagr([100, 110, 121]) -> 0.10
    """
    if len(history) < 2 or history[0] <= 0 or history[-1] <= 0:
        return None
    years = len(history) - 1
    return (history[-1] / history[0]) ** (1 / years) - 1


def suggest_growth(
    history: list[float],
    floor: float = 0.0,
    cap: float = 0.15,
    default: float = 0.05,
) -> tuple[float, str]:
    """Starting growth rate from history, clamped to [floor, cap].

    Returns (growth, explanation) so the user can see where the number came from.
    """
    cagr = historical_cagr(history)
    if cagr is None:
        return default, f"history unusable for CAGR -> default {default:.1%}"
    clamped = min(max(cagr, floor), cap)
    if clamped != cagr:
        return clamped, f"historical CAGR {cagr:.1%} clamped to {clamped:.1%}"
    return cagr, f"historical CAGR {cagr:.1%}"


def growth_path(start_growth: float, terminal_growth: float, years: int) -> list[float]:
    """Fade growth linearly from start_growth toward terminal_growth.

    growth_path(0.11, 0.03, 5) -> [0.11, 0.094, 0.078, 0.062, 0.046]
    Year 1 uses the full start rate. Each year steps 1/years of the way down,
    so the forecast lands close to the terminal rate right before it takes over.
    """
    if years < 1:
        raise ValueError(f"Need at least 1 forecast year, got {years}")
    step = (terminal_growth - start_growth) / years
    return [start_growth + step * t for t in range(years)]


# --- Reverse DCF -----------------------------------------------------------


def implied_growth(
    target_price: float,
    base_fcf: float,
    rate: float,
    terminal_growth: float,
    years: int,
    debt: float,
    cash: float,
    shares: float,
    low: float = -0.50,
    high: float = 1.00,
    tolerance: float = 1e-7,
) -> float | None:
    """Reverse DCF: the starting growth rate that makes the DCF equal target_price.

    Growth fades from the answer toward terminal_growth (same as growth_path).
    Uses bisection: price rises with growth, so keep halving the [low, high]
    range until it is tighter than `tolerance` (like Excel's Goal Seek).
    Returns None if no growth in [low, high] reaches the price, or if
    base_fcf <= 0 (growth then makes the value MORE negative, so the search fails).
    """
    if base_fcf <= 0:
        return None

    def price_at(g: float) -> float:
        path = growth_path(g, terminal_growth, years)
        return dcf_price(base_fcf, path, rate, terminal_growth, debt, cash, shares)

    if not price_at(low) <= target_price <= price_at(high):
        return None
    while high - low > tolerance:
        mid = (low + high) / 2
        if price_at(mid) < target_price:
            low = mid   # price too low -> need more growth
        else:
            high = mid  # price too high -> need less growth
    return (low + high) / 2
