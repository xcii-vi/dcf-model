"""DCF valuation from the command line.

Usage examples:
    python main.py AAPL
    python main.py MSFT --base avg3
    python main.py AAPL --wacc 0.09 --tg 0.03      # test your own discount rate
    python main.py NVDA --growth 0.15 --years 10

Three layers:
    value_company()  - does the thinking, returns results, prints nothing (testable)
    print_report()   - does the showing
    main()           - reads your options, fetches data, handles errors
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass, field

import pandas as pd

from data import CompanyData, CompanyDataError, fetch_company
from dcf import (
    discount_factor,
    enterprise_value,
    equity_value,
    growth_path,
    historical_cagr,
    implied_growth,
    project_fcf,
    sensitivity_table,
    suggest_growth,
    value_per_share,
)
from wacc import build_wacc

TV_SHARE_WARNING = 0.75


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
    """Starting free cash flow: the latest year, or the average of the last 3."""
    if method == "avg3":
        last = history[-3:]
        return sum(last) / len(last), f"average of last {len(last)} years"
    return history[-1], "latest fiscal year"


def value_company(
    company: CompanyData,
    risk_free: float = 0.042,
    equity_risk_premium: float = 0.055,
    terminal_growth: float = 0.025,
    years: int = 5,
    wacc_override: float | None = None,
    growth_override: float | None = None,
    base: str = "latest",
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
        start_g, growth_note = growth_override, "your --growth input"
    else:
        start_g, growth_note = suggest_growth(company.fcf_history)
    rates = growth_path(start_g, terminal_growth, years)

    if wacc_override is not None:
        wacc_parts, rate = None, wacc_override
    else:
        wacc_parts = build_wacc(
            risk_free=risk_free,
            beta=company.beta,
            equity_risk_premium=equity_risk_premium,
            pre_tax_cost_of_debt=company.pre_tax_cost_of_debt,
            tax_rate=company.tax_rate,
            equity_value=company.market_cap,
            debt_value=company.total_debt,
        )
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

    grid_rates = [rate + d for d in (-0.02, -0.01, 0.0, 0.01, 0.02)]  # exact, so the middle row = base case
    grid_growths = [round(terminal_growth + d, 4) for d in (-0.01, -0.005, 0.0, 0.005, 0.01)]
    grid = sensitivity_table(
        base_fcf, rates, grid_rates, grid_growths,
        company.total_debt, company.total_cash, company.shares,
    )

    market_g = implied_growth(
        company.price, base_fcf, rate, terminal_growth, years,
        company.total_debt, company.total_cash, company.shares,
    )

    return Valuation(
        company=company, base_fcf=base_fcf, base_note=base_note,
        growth_rates=rates, growth_note=growth_note, wacc_parts=wacc_parts,
        rate=rate, terminal_growth=terminal_growth, fcfs=fcfs, ev=ev,
        equity=equity, price_per_share=per_share,
        upside=per_share / company.price - 1, grid=grid,
        market_implied_growth=market_g, warnings=warnings,
    )


# --- printing ----------------------------------------------------------------


def bn(x: float) -> str:
    """Format a big number in billions: 136056000000 -> '136.06bn'."""
    return f"{x / 1e9:,.2f}bn"


def print_report(v: Valuation) -> None:
    c = v.company
    line = "-" * 64
    print(f"\n{c.name} ({c.ticker})  |  currency: {c.currency}")
    print(line)

    print("1) INPUTS")
    hist = ", ".join(f"{y[:4]}: {bn(f)}" for y, f in zip(c.fcf_years, c.fcf_history))
    print(f"   FCF history        {hist}")
    print(f"   Base FCF           {bn(v.base_fcf)}  ({v.base_note})")
    print(f"   Growth path        {', '.join(f'{g:.1%}' for g in v.growth_rates)}  ({v.growth_note})")
    print(f"   Terminal growth    {v.terminal_growth:.2%}")
    if v.wacc_parts:
        w = v.wacc_parts
        print(f"   Cost of equity     {w['cost_of_equity']:.2%}  (CAPM, beta {c.beta:.2f})")
        print(f"   Cost of debt (AT)  {w['after_tax_cost_of_debt']:.2%}  "
              f"(pre-tax {c.pre_tax_cost_of_debt:.2%}, tax {c.tax_rate:.1%})")
        print(f"   Weights E / D      {w['weight_equity']:.1%} / {w['weight_debt']:.1%}")
        print(f"   WACC               {v.rate:.2%}")
    else:
        print(f"   WACC               {v.rate:.2%}  (your --wacc input)")
    print(line)

    print("2) PROJECTION")
    print(f"   {'Year':>4} {'Growth':>8} {'FCF':>12} {'Disc. factor':>13} {'PV':>12}")
    for t, (g, f) in enumerate(zip(v.growth_rates, v.fcfs), start=1):
        df = discount_factor(v.rate, t)
        print(f"   {t:>4} {g:>8.1%} {bn(f):>12} {df:>13.4f} {bn(f * df):>12}")
    print(line)

    print("3) VALUATION")
    e = v.ev
    print(f"   PV of forecast FCFs   {bn(e['pv_fcfs']):>12}")
    print(f"   PV of terminal value  {bn(e['pv_terminal_value']):>12}  ({e['tv_share']:.0%} of EV)")
    print(f"   Enterprise value      {bn(e['enterprise_value']):>12}")
    print(f"   - Debt                {bn(c.total_debt):>12}")
    print(f"   + Cash                {bn(c.total_cash):>12}")
    print(f"   = Equity value        {bn(v.equity):>12}")
    print(f"   / Shares              {c.shares / 1e9:>10.3f}bn")
    print(f"\n   Intrinsic value / share   {v.price_per_share:>10,.2f}")
    print(f"   Current price             {c.price:>10,.2f}")
    verdict = "UNDERVALUED" if v.upside > 0 else "OVERVALUED"
    print(f"   Upside / downside         {v.upside:>+10.1%}   -> model says {verdict}")
    print(line)

    print("4) SENSITIVITY: value per share (rows = WACC, columns = terminal growth)")
    g = v.grid.copy()
    header = "   WACC \\ g " + "".join(f"{col:>10.1%}" for col in g.columns)
    print(header)
    for r, row in g.iterrows():
        mark = "*" if abs(r - v.rate) < 1e-9 else " "
        cells = "".join(f"{x:>10,.2f}" if pd.notna(x) else f"{'n/a':>10}" for x in row)
        print(f"   {mark}{r:>8.2%} {cells}")
    print("   (* = base case row; middle column = base terminal growth)")
    print(line)

    print("5) REVERSE DCF: what growth is the market price assuming?")
    hist_g = historical_cagr(c.fcf_history)
    hist_txt = f"{hist_g:.1%}" if hist_g is not None else "n/a"
    if v.market_implied_growth is None:
        print("   Can't solve: no starting growth between -50% and +100% gives today's price")
        print("   (or base FCF is negative).")
    else:
        mg = v.market_implied_growth
        path = growth_path(mg, v.terminal_growth, len(v.growth_rates))
        print(f"   At WACC {v.rate:.2%}, the price {c.price:,.2f} implies starting FCF growth of {mg:.1%}")
        print(f"   fading: {', '.join(f'{g:.1%}' for g in path)} -> {v.terminal_growth:.1%} forever")
        print(f"   Historical FCF CAGR: {hist_txt}   |   Model used: {v.growth_rates[0]:.1%}")

    if v.warnings:
        print(line)
        print("WARNINGS / DATA NOTES")
        for w in v.warnings:
            print(f"   ! {w}")
    print()


# --- command line --------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="DCF valuation with live Yahoo Finance data.")
    p.add_argument("ticker", help="stock ticker, e.g. AAPL, MSFT, VOD.L")
    p.add_argument("--rf", type=float, default=0.042, help="risk-free rate (default 0.042)")
    p.add_argument("--erp", type=float, default=0.055, help="equity risk premium (default 0.055)")
    p.add_argument("--tg", type=float, default=0.025, help="terminal growth (default 0.025)")
    p.add_argument("--years", type=int, default=5, help="forecast years (default 5)")
    p.add_argument("--wacc", type=float, help="use this discount rate instead of CAPM/WACC")
    p.add_argument("--growth", type=float, help="starting growth rate instead of historical")
    p.add_argument("--base", choices=["latest", "avg3"], default="latest",
                   help="base FCF: latest year or 3-year average (default latest)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # hide Yahoo's raw HTTP noise
    try:
        company = fetch_company(args.ticker)
        valuation = value_company(
            company,
            risk_free=args.rf,
            equity_risk_premium=args.erp,
            terminal_growth=args.tg,
            years=args.years,
            wacc_override=args.wacc,
            growth_override=args.growth,
            base=args.base,
        )
    except (CompanyDataError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print_report(valuation)
    return 0


if __name__ == "__main__":
    sys.exit(main())
