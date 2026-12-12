"""DCF valuation from the command line.

Usage examples:
    python main.py AAPL                          # full report for one company
    python main.py AAPL MSFT GOOGL NVDA          # comparison table (screener)
    python main.py AAPL MSFT --excel             # also save a live Excel model
    python main.py AAPL --wacc 0.09 --tg 0.03    # test your own discount rate
    python main.py NVDA --growth 0.15 --years 10

The thinking lives in valuation.py and scenarios.py. This file only reads
your options, fetches data, prints, and handles errors.
"""

from __future__ import annotations

import argparse
import logging
import sys

import pandas as pd

from data import CompanyDataError, fetch_company, fiscal_year_label
from dcf import discount_factor, growth_path, historical_cagr
from scenarios import ScenarioSet, run_scenarios
from valuation import BASE_METHODS, Valuation

LINE = "-" * 64


def bn(x: float) -> str:
    """Format a big number in billions: 136056000000 -> '136.06bn'."""
    return f"{x / 1e9:,.2f}bn"


def pct(x: float | None, digits: int = 1) -> str:
    return "n/a" if x is None else f"{x:.{digits}%}"


# --- single-company report ----------------------------------------------------


def print_report(v: Valuation) -> None:
    c = v.company
    print(f"\n{c.name} ({c.ticker})  |  currency: {c.currency}")
    print(LINE)

    print("1) INPUTS")
    hist = ", ".join(f"{fiscal_year_label(y)}: {bn(f)}" for y, f in zip(c.fcf_years, c.fcf_history))
    print(f"   FCF history        {hist}")
    print(f"   Base FCF           {bn(v.base_fcf)}  ({v.base_note})")
    print(f"   Growth path        {', '.join(f'{g:.1%}' for g in v.growth_rates)}  ({v.growth_note})")
    print(f"   Terminal growth    {v.terminal_growth:.2%}")
    if v.wacc_parts:
        w = v.wacc_parts
        print(f"   Cost of equity     {w['cost_of_equity']:.2%}  (CAPM, adjusted beta {w['beta']:.2f}, raw {c.beta:.2f})")
        print(f"   Cost of debt (AT)  {w['after_tax_cost_of_debt']:.2%}  "
              f"(pre-tax {w['pre_tax_cost_of_debt']:.2%}, tax {c.tax_rate:.1%})")
        print(f"   Weights E / D      {w['weight_equity']:.1%} / {w['weight_debt']:.1%}")
        print(f"   WACC               {v.rate:.2%}")
    else:
        print(f"   WACC               {v.rate:.2%}  (your --wacc input)")
    print(LINE)

    print("2) PROJECTION")
    print(f"   {'Year':>4} {'Growth':>8} {'FCF':>12} {'Disc. factor':>13} {'PV':>12}")
    for t, (g, f) in enumerate(zip(v.growth_rates, v.fcfs), start=1):
        df = discount_factor(v.rate, t)
        print(f"   {t:>4} {g:>8.1%} {bn(f):>12} {df:>13.4f} {bn(f * df):>12}")
    print(LINE)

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
    print(LINE)

    print("4) SENSITIVITY: value per share (rows = WACC, columns = terminal growth)")
    print("   WACC \\ g " + "".join(f"{col:>10.1%}" for col in v.grid.columns))
    for r, row in v.grid.iterrows():
        mark = "*" if abs(r - v.rate) < 1e-9 else " "
        cells = "".join(f"{x:>10,.2f}" if pd.notna(x) else f"{'n/a':>10}" for x in row)
        print(f"   {mark}{r:>8.2%} {cells}")
    print("   (* = base case row; middle column = base terminal growth)")
    print(LINE)

    print("5) REVERSE DCF: what growth is the market price assuming?")
    if v.market_implied_growth is None:
        print("   Can't solve: no starting growth between -50% and +100% gives today's price")
        print("   (or base FCF is negative).")
    else:
        mg = v.market_implied_growth
        path = growth_path(mg, v.terminal_growth, len(v.growth_rates))
        print(f"   At WACC {v.rate:.2%}, the price {c.price:,.2f} implies starting FCF growth of {mg:.1%}")
        print(f"   fading: {', '.join(f'{g:.1%}' for g in path)} -> {v.terminal_growth:.1%} forever")
        print(f"   Historical FCF CAGR: {pct(historical_cagr(c.fcf_history))}   |   "
              f"Model used: {v.growth_rates[0]:.1%}")


def print_scenarios(s: ScenarioSet) -> None:
    print(LINE)
    print("6) SCENARIOS")
    print(f"   {'':<6} {'Prob':>5} {'Start g':>8} {'WACC':>7} {'Term g':>7} {'Base FCF':>10} "
          f"{'Value':>9} {'Upside':>8}")
    for inp in s.inputs:
        v = s.valuations[inp.name]
        print(f"   {inp.name:<6} {inp.probability:>5.0%} {inp.start_growth:>8.1%} {inp.wacc:>7.2%} "
              f"{inp.terminal_growth:>7.1%} {bn(v.base_fcf):>10} {v.price_per_share:>9,.2f} "
              f"{v.upside:>+8.1%}")
    print(f"   {'Probability-weighted value':<55} {s.weighted_value:>9,.2f} {s.weighted_upside:>+8.1%}")
    print("   Bear: growth -half (min 2pt), WACC +1pt, terminal 1pt lower, base FCF = lower of latest/3yr avg")
    print("   Bull: growth +half (min 2pt, max 25%), WACC -1pt, terminal +0.5pt")


def print_warnings(v: Valuation) -> None:
    if v.company.sources:
        print(LINE)
        print("DATA SOURCES")
        for item, src in v.company.sources.items():
            print(f"   {item:<16} {src}")
    if v.warnings:
        print(LINE)
        print("WARNINGS / DATA NOTES")
        for w in v.warnings:
            print(f"   ! {w}")
    print()


# --- multi-company comparison --------------------------------------------------


def print_comparison(results: list[ScenarioSet], failures: dict[str, str]) -> None:
    ranked = sorted(results, key=lambda r: r.weighted_upside, reverse=True)
    print("\nDCF COMPARISON (sorted by probability-weighted upside)")
    head = (f"{'Ticker':<8} {'Price':>9} {'Bear':>9} {'Base':>9} {'Bull':>9} {'Weighted':>9} "
            f"{'Upside':>8} {'WACC':>7} {'Hist g':>7} {'Mkt g':>7} {'TV%':>5}")
    print("-" * len(head))
    print(head)
    print("-" * len(head))
    for r in ranked:
        b, c = r.base, r.company
        flag = "*" if b.warnings else " "
        print(f"{c.ticker + flag:<8} {c.price:>9,.2f} "
              f"{r.valuations['Bear'].price_per_share:>9,.2f} {b.price_per_share:>9,.2f} "
              f"{r.valuations['Bull'].price_per_share:>9,.2f} {r.weighted_value:>9,.2f} "
              f"{r.weighted_upside:>+8.1%} {b.rate:>7.2%} {pct(historical_cagr(c.fcf_history)):>7} "
              f"{pct(b.market_implied_growth):>7} {b.ev['tv_share']:>5.0%}")
    print("-" * len(head))
    print("Hist g = historical FCF CAGR | Mkt g = growth implied by today's price (reverse DCF)")
    if any(r.base.warnings for r in results):
        print("* = has data notes/warnings: run that ticker on its own to see them")
    for ticker, err in failures.items():
        print(f"SKIPPED {ticker}: {err}")
    print()


# --- command line --------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="DCF valuation from SEC EDGAR filings (price and beta from Yahoo Finance).")
    p.add_argument("tickers", nargs="+", help="one or more tickers, e.g. AAPL MSFT VOD.L")
    p.add_argument("--rf", type=float, default=0.042, help="risk-free rate (default 0.042)")
    p.add_argument("--erp", type=float, default=0.055, help="equity risk premium (default 0.055)")
    p.add_argument("--tg", type=float, default=0.025, help="terminal growth (default 0.025)")
    p.add_argument("--years", type=int, default=10, help="forecast years (default 10)")
    p.add_argument("--wacc", type=float, help="use this discount rate instead of CAPM/WACC")
    p.add_argument("--growth", type=float, help="starting growth rate instead of historical")
    p.add_argument("--base", choices=BASE_METHODS, default="latest",
                   help="base FCF: latest, avg3 (3-yr average) or conservative (lower of the two)")
    p.add_argument("--excel", nargs="?", const="", metavar="PATH",
                   help="save a live Excel model (default path: exports/dcf_<tickers>_<date>.xlsx)")
    p.add_argument("--detail", action="store_true",
                   help="with several tickers, also print each full report")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)  # hide Yahoo's raw HTTP noise
    tickers = list(dict.fromkeys(t.upper() for t in args.tickers))  # de-duplicate, keep order
    settings = dict(risk_free=args.rf, equity_risk_premium=args.erp,
                    terminal_growth=args.tg, years=args.years)

    results: list[ScenarioSet] = []
    failures: dict[str, str] = {}
    for t in tickers:
        if len(tickers) > 1:
            print(f"fetching {t}...", file=sys.stderr)
        try:
            company = fetch_company(t)
            results.append(run_scenarios(
                company, wacc_override=args.wacc, growth_override=args.growth,
                base=args.base, **settings,
            ))
        except (CompanyDataError, ValueError) as e:
            failures[t] = str(e)

    if not results:
        for t, err in failures.items():
            print(f"Error ({t}): {err}", file=sys.stderr)
        return 1

    if len(tickers) == 1 or args.detail:
        for r in results:
            print_report(r.base)
            print_scenarios(r)
            print_warnings(r.base)
    if len(tickers) > 1:
        print_comparison(results, failures)

    if args.excel is not None:
        from export import default_path, write_workbook  # only needs openpyxl when used
        name_from = [r.company.ticker for r in results]  # only tickers that made it in
        path = write_workbook(results, args.excel or default_path(name_from), settings)
        print(f"Excel model saved: {path.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
