# DCF Model in Python

**Live demo: [dcf-model-iota.vercel.app](https://dcf-model-iota.vercel.app)**

A Discounted Cash Flow (DCF) valuation built in Python instead of Excel. It pulls official financials from the SEC's EDGAR API (prices from Yahoo Finance), builds the discount rate with CAPM/WACC, runs bull/base/bear scenarios, compares several companies side by side, and exports a **live Excel model** (real formulas, not pasted values).

Every step of the model is a small, tested function (`def`), so changing the discount rate or growth takes one flag instead of a rebuilt spreadsheet.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # app + test tools

.venv/bin/python main.py AAPL                    # command line
.venv/bin/uvicorn app:app --port 8010            # website -> http://127.0.0.1:8010
```

## Data: official SEC filings first

US companies' cash flow, capex, debt, cash, shares, tax and interest come straight from their 10-K/10-Q filings via the SEC's free EDGAR API (`sec.py`). Price and beta come from Yahoo Finance, which is also the fallback for companies the SEC doesn't cover (e.g. `VOD.L`). Every result lists the source of each number.

The SEC requires every app to identify itself, so set one setting before running:

```bash
cp .env.example .env    # then edit: SEC_USER_AGENT="Your Name your.email@example.com"
```

On Vercel, add the same `SEC_USER_AGENT` under Project → Settings → Environment Variables. `.env` is git-ignored; without it the model still runs on Yahoo data and says so.

## Website

`app.py` (FastAPI) wraps the same functions in a small web API, and `frontend/` is a dependency-free site (HTML, CSS, vanilla JS, hand-drawn SVG charts):

- Ticker chips (up to 5), live assumptions that re-value as you type (data is cached for 15 minutes), shareable URLs
- Comparison "football field" (bear → bull range, weighted value, today's price), ranked table
- Per company: value tiles, scenarios, FCF projection chart + table, EV → equity bridge, WACC build-up, sensitivity heatmap, reverse DCF, data notes
- One-click download of the live Excel model
- Light and dark mode, reduced-motion support, works on mobile

| Endpoint | Returns |
|---|---|
| `GET /api/value?tickers=AAPL,MSFT&rf=&erp=&tg=&years=&wacc=&growth=&base=` | JSON valuation (rates as decimals) |
| `GET /api/excel?...same...` | `.xlsx` download |
| `GET /api/docs` | interactive API docs |

**Deploying to Vercel:** `pyproject.toml` points Vercel at `app:app`; `app.frontend()` serves `frontend/` (promoted to Vercel's CDN on deploy). Import the GitHub repo in Vercel and every push redeploys. Note that Yahoo Finance can rate-limit cloud servers, so the first deploy is also a test of the data source.

## Examples

```bash
python main.py AAPL                       # full report for one company
python main.py AAPL MSFT GOOGL NVDA       # comparison table, ranked by weighted upside
python main.py AAPL MSFT --excel          # also save a live Excel model to exports/
python main.py AAPL MSFT --detail         # comparison + every full report
python main.py MSFT --base avg3           # smooth a lumpy FCF year with a 3-year average
python main.py AAPL --wacc 0.09           # test your own discount rate
python main.py AAPL --tg 0.03 --years 5   # shorter forecast, higher terminal growth
python main.py NVDA --growth 0.15         # override the starting growth rate
```

| Option | Meaning | Default |
|---|---|---|
| `--rf` | risk-free rate | 0.042 |
| `--erp` | equity risk premium | 0.055 |
| `--tg` | terminal (perpetual) growth | 0.025 |
| `--years` | forecast years | 10 |
| `--wacc` | use this discount rate instead of CAPM/WACC | computed |
| `--growth` | starting growth rate (fades to `--tg`) | historical FCF CAGR, clamped 0–15% |
| `--base` | base FCF: `latest` year, `avg3`, or `conservative` (lower of the two) | latest |
| `--excel [PATH]` | save a live Excel model | `exports/dcf_<tickers>_<date>.xlsx` |
| `--detail` | with several tickers, also print each full report | off |

## How the model works

1. **Free cash flow history**: operating cash flow − capex from the last four 10-K filings (Yahoo as fallback).
2. **Growth**: historical CAGR, clamped to 0–15%, fading linearly toward terminal growth.
3. **Discount rate (WACC)**:
   - Cost of equity = risk-free rate + beta × equity risk premium (CAPM), using an **adjusted beta** (⅔ × measured beta + ⅓ × 1.0, the Blume adjustment Bloomberg uses), because measured betas are noisy and drift toward the market's 1.0
   - Pre-tax cost of debt = interest expense / debt, but **never below the risk-free rate** (old, cheap bonds understate what new borrowing costs)
   - After-tax cost of debt = pre-tax cost of debt × (1 − tax rate)
   - WACC = E/(E+D) × cost of equity + D/(E+D) × after-tax cost of debt
4. **Terminal value**: Gordon growth, FCF × (1 + g) / (WACC − g)
5. **Enterprise value** = PV of forecast FCFs + PV of terminal value
6. **Equity value** = EV − debt + cash, **÷ shares** = intrinsic value per share
7. **Sensitivity grid**: value per share across WACC ±2% × terminal growth ±1%; cells where WACC is within 1 point of growth are marked n/m (not meaningful), because terminal value = FCF / (WACC − g) explodes there
8. **Reverse DCF**: solves for the starting growth the current share price implies (bisection search, like Excel's Goal Seek), so you can compare it with history

```
5) REVERSE DCF: what growth is the market price assuming?
   At WACC 9.97%, the price 347.64 implies starting FCF growth of 44.6%
   fading: 44.6%, 36.2%, 27.8%, 19.4%, 10.9% -> 2.5% forever
   Historical FCF CAGR: 11.0%   |   Model used: 11.0%
```

9. **Scenarios**: bear / base / bull weighted 25 / 50 / 25. Each shift is sized to something real:

| | Bear | Base | Bull | Why |
|---|---|---|---|---|
| Starting growth | −half (≥2 pts) | historical | +half (≥2 pts, cap 25%) | few firms sustain >20–25% FCF growth |
| WACC | +1 pt | CAPM | −1 pt | ±0.2 beta uncertainty × ~5.5% ERP ≈ ±1.1 pts |
| Terminal growth | −1 pt | 2.5% | +0.5 pt | must stay below long-run nominal GDP (~4%) |
| Base FCF | lower of latest / 3-yr avg | latest | latest | no credit for a peak year in the bear case |

## Excel export

`--excel` writes a Summary sheet (one row per company, ranked, ticker links to its sheet) and one model sheet per company:
- **Yellow cells are inputs** (base FCF, terminal growth, debt, cash, shares, yearly growth). Change one and the projection, terminal value, EV, equity, value per share and upside **recalculate in Excel**.
- **WACC build-up** as live formulas: risk-free rate, raw beta → adjusted beta, ERP → CAPM cost of equity; interest / debt → cost of debt (floored at risk-free) → after-tax; market-value weights → WACC. Change beta and the whole model moves.
- **Live sensitivity grid**: every cell re-runs the DCF with its own WACC and terminal growth, and the grid re-centres when you change the WACC or growth inputs
- Scenario table with a live `SUMPRODUCT` probability-weighted value
- Red→green heatmap, reverse DCF, FCF history, data sources and notes

The model prints warnings when the base FCF is negative, when the terminal value is more than 75% of EV, and whenever a data default was used (missing beta, stale interest expense, currency mismatch).

## Project layout

| File | Role |
|---|---|
| `dcf.py` | DCF math: projection, discounting, terminal value, sensitivity grid, growth helpers, reverse DCF |
| `wacc.py` | CAPM cost of equity, after-tax cost of debt, WACC |
| `sec.py` | official financials from SEC EDGAR (10-K/10-Q XBRL facts) |
| `data.py` | combines SEC + Yahoo into one clean company record, labelling every source |
| `valuation.py` | the valuation brain: one company + assumptions → full result (no printing, no internet) |
| `scenarios.py` | bear / base / bull rules and probability-weighted value |
| `export.py` | live Excel workbook (openpyxl) |
| `main.py` | command-line tool: single report or multi-ticker comparison |
| `app.py` | web API (FastAPI) + serves the website |
| `frontend/` | the website: `index.html`, `styles.css`, `app.js` |
| `tests/` | 87 tests based on calculator-checkable examples; all offline |

```bash
.venv/bin/python -m pytest
```

## Limitations

A DCF is only as good as its assumptions. Small changes to WACC and terminal growth move the result a lot; the sensitivity grid exists to make that visible. Filed data can be restated, and companies label line items differently; the data-sources list shows exactly what was used. This is a learning project, not investment advice.
