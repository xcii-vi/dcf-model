"""Web API + website for the DCF model (FastAPI).

Run locally:
    .venv/bin/uvicorn app:app --reload
    then open http://127.0.0.1:8000

Endpoints (all reuse the same functions as the command line):
    GET /api/value?tickers=AAPL,MSFT[&rf=&erp=&tg=&years=&wacc=&growth=&base=]
    GET /api/excel?...same parameters...   -> live Excel model download
    GET /api/health
The website itself lives in frontend/ and is served at /.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import Response

from data import CompanyData, CompanyDataError, fetch_company
from dcf import discount_factor, historical_cagr
from export import workbook_bytes
from scenarios import ScenarioSet, run_scenarios
from valuation import BASE_METHODS

MAX_TICKERS = 5
CACHE_SECONDS = 15 * 60

logging.getLogger("yfinance").setLevel(logging.CRITICAL)
app = FastAPI(title="DCF Model API", docs_url="/api/docs", openapi_url="/api/openapi.json")


# --- data cache (per server instance) ------------------------------------------

_cache: dict[str, tuple[float, CompanyData]] = {}
_cache_lock = threading.Lock()


def get_company(ticker: str) -> CompanyData:
    """fetch_company with a 15-minute memory, so re-running assumptions is instant."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(ticker)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    company = fetch_company(ticker)
    with _cache_lock:
        _cache[ticker] = (now, company)
    return company


# --- request handling ------------------------------------------------------------


def parse_tickers(raw: str) -> list[str]:
    tickers = [t.strip().upper() for t in raw.replace(" ", ",").split(",") if t.strip()]
    tickers = list(dict.fromkeys(tickers))  # de-duplicate, keep order
    if not tickers:
        raise HTTPException(400, "Enter at least one ticker, e.g. AAPL.")
    if len(tickers) > MAX_TICKERS:
        raise HTTPException(400, f"Up to {MAX_TICKERS} tickers at a time, got {len(tickers)}.")
    for t in tickers:
        if len(t) > 12 or not all(ch.isalnum() or ch in ".-^=" for ch in t):
            raise HTTPException(400, f"'{t}' doesn't look like a ticker.")
    return tickers


def run_all(tickers: list[str], settings: dict, wacc, growth, base) -> tuple[list[ScenarioSet], dict]:
    """Fetch tickers in parallel, value each; failures are reported, not fatal."""
    def one(t: str):
        try:
            company = get_company(t)
            return run_scenarios(company, wacc_override=wacc, growth_override=growth,
                                 base=base, **settings), None
        except (CompanyDataError, ValueError) as e:
            return None, str(e)

    with ThreadPoolExecutor(max_workers=len(tickers)) as pool:
        outcomes = list(pool.map(one, tickers))
    results = [r for r, _ in outcomes if r is not None]
    failures = {t: err for t, (_, err) in zip(tickers, outcomes) if err is not None}
    return results, failures


def _num(x):
    """JSON can't hold NaN/inf: turn them into null."""
    if x is None:
        return None
    x = float(x)
    return None if math.isnan(x) or math.isinf(x) else x


def to_json(s: ScenarioSet) -> dict:
    """Everything the website needs to draw one company."""
    c, v = s.company, s.base
    years = list(range(1, len(v.fcfs) + 1))
    dfs = [discount_factor(v.rate, t) for t in years]
    return {
        "ticker": c.ticker, "name": c.name, "currency": c.currency,
        "price": c.price, "market_cap": c.market_cap, "shares": c.shares,
        "debt": c.total_debt, "cash": c.total_cash, "beta": c.beta,
        "tax_rate": c.tax_rate, "pre_tax_cost_of_debt": c.pre_tax_cost_of_debt,
        "fcf_history": c.fcf_history, "fcf_years": c.fcf_years,
        "historical_cagr": historical_cagr(c.fcf_history),
        "base": {
            "base_fcf": v.base_fcf, "base_note": v.base_note,
            "growth_rates": v.growth_rates, "growth_note": v.growth_note,
            "wacc": v.rate, "wacc_parts": v.wacc_parts, "terminal_growth": v.terminal_growth,
            "years": years, "fcfs": v.fcfs, "discount_factors": dfs,
            "pvs": [f * d for f, d in zip(v.fcfs, dfs)],
            "ev": {k: _num(val) for k, val in v.ev.items()},
            "equity": v.equity, "value_per_share": v.price_per_share, "upside": v.upside,
            "market_implied_growth": v.market_implied_growth,
            "grid": {
                "rates": list(v.grid.index),
                "growths": list(v.grid.columns),
                "values": [[_num(x) for x in row] for row in v.grid.values.tolist()],
            },
        },
        "scenarios": [
            {"name": i.name, "probability": i.probability, "start_growth": i.start_growth,
             "wacc": i.wacc, "terminal_growth": i.terminal_growth,
             "base_fcf": s.valuations[i.name].base_fcf,
             "value_per_share": s.valuations[i.name].price_per_share,
             "upside": s.valuations[i.name].upside}
            for i in s.inputs
        ],
        "weighted_value": s.weighted_value,
        "weighted_upside": s.weighted_upside,
        "warnings": v.warnings,
        "sources": c.sources,
    }


# Shared query parameters (decimals: 4.2% = 0.042)
def _params(
    tickers: str = Query(..., description="comma-separated, e.g. AAPL,MSFT"),
    rf: float = Query(0.042, ge=0, le=0.20),
    erp: float = Query(0.055, ge=0, le=0.20),
    tg: float = Query(0.025, ge=-0.02, le=0.05),
    years: int = Query(10, ge=1, le=15),
    wacc: float | None = Query(None, ge=0.01, le=0.40),
    growth: float | None = Query(None, ge=-0.5, le=1.0),
    base: str = Query("latest"),
):
    if base not in BASE_METHODS:
        raise HTTPException(400, f"base must be one of {', '.join(BASE_METHODS)}")
    settings = dict(risk_free=rf, equity_risk_premium=erp, terminal_growth=tg, years=years)
    return parse_tickers(tickers), settings, wacc, growth, base


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/value")
def value(params: tuple = Depends(_params)):
    ticks, settings, wacc, growth, base = params
    results, failures = run_all(ticks, settings, wacc, growth, base)
    if not results:
        raise HTTPException(404, {"message": "No company could be valued.", "failures": failures})
    ranked = sorted(results, key=lambda r: r.weighted_upside, reverse=True)
    return {
        "settings": {**settings, "wacc_override": wacc, "growth_override": growth, "base": base},
        "results": [to_json(r) for r in ranked],
        "failures": failures,
    }


@app.get("/api/excel")
def excel(params: tuple = Depends(_params)):
    ticks, settings, wacc, growth, base = params
    results, failures = run_all(ticks, settings, wacc, growth, base)
    if not results:
        raise HTTPException(404, {"message": "No company could be valued.", "failures": failures})
    name = "_".join(r.company.ticker for r in results)
    filename = f"dcf_{name}_{dt.date.today().isoformat()}.xlsx"
    return Response(
        content=workbook_bytes(results, settings),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# The website. API routes above always win over these files.
# Absolute path: works no matter which folder the server starts in (Vercel!)
app.frontend("/", directory=Path(__file__).resolve().parent / "frontend")
