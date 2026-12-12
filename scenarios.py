"""Bull / Base / Bear scenarios and a probability-weighted value.

Every bull and bear assumption is a shift from the base case, sized to
something real:
- Growth: +/- half of base growth (at least 2 pts), bull capped at 25%.
  Few companies sustain FCF growth above ~20-25% for long.
- WACC: +/- 1 pt. A typical beta estimate is +/- 0.2 uncertain; times a
  ~5.5% equity risk premium that is about +/- 1.1 pts.
- Terminal growth: bear -1 pt, bull +0.5 pt. Perpetual growth must stay
  below long-run nominal GDP (~4%).
- Base FCF: the bear case uses the LOWER of the latest year and the 3-yr average.
- Probabilities 25 / 50 / 25.
"""

from __future__ import annotations

from dataclasses import dataclass

from data import CompanyData
from valuation import Valuation, value_company

GROWTH_SHIFT_SHARE = 0.5     # bull/bear move growth by half of base...
GROWTH_SHIFT_MIN = 0.02      # ...but at least 2 percentage points
BULL_GROWTH_CAP = 0.25
WACC_SHIFT = 0.01
BEAR_TG_SHIFT = -0.01
BULL_TG_SHIFT = 0.005
MIN_WACC_TG_SPREAD = 0.02    # keep WACC at least 2 pts above terminal growth
PROBABILITIES = {"Bear": 0.25, "Base": 0.50, "Bull": 0.25}


@dataclass
class ScenarioInputs:
    name: str
    probability: float
    start_growth: float
    wacc: float
    terminal_growth: float
    base: str


@dataclass
class ScenarioSet:
    company: CompanyData
    inputs: list[ScenarioInputs]
    valuations: dict[str, Valuation]      # "Bear" / "Base" / "Bull" -> Valuation
    weighted_value: float
    weighted_upside: float

    @property
    def base(self) -> Valuation:
        return self.valuations["Base"]


def scenario_inputs(
    base_growth: float, base_wacc: float, base_tg: float, base_method: str = "latest"
) -> list[ScenarioInputs]:
    """Work out Bear / Base / Bull assumptions from the base case. Pure math."""
    shift = max(GROWTH_SHIFT_SHARE * abs(base_growth), GROWTH_SHIFT_MIN)

    bear_tg = base_tg + BEAR_TG_SHIFT
    bear = ScenarioInputs(
        "Bear", PROBABILITIES["Bear"],
        start_growth=base_growth - shift,
        wacc=base_wacc + WACC_SHIFT,
        terminal_growth=bear_tg,
        base="conservative",
    )
    base = ScenarioInputs(
        "Base", PROBABILITIES["Base"],
        start_growth=base_growth, wacc=base_wacc, terminal_growth=base_tg, base=base_method,
    )
    bull_tg = base_tg + BULL_TG_SHIFT
    bull = ScenarioInputs(
        "Bull", PROBABILITIES["Bull"],
        start_growth=min(base_growth + shift, max(BULL_GROWTH_CAP, base_growth)),
        wacc=max(base_wacc - WACC_SHIFT, bull_tg + MIN_WACC_TG_SPREAD),
        terminal_growth=bull_tg,
        base=base_method,
    )
    return [bear, base, bull]


def run_scenarios(
    company: CompanyData,
    risk_free: float = 0.042,
    equity_risk_premium: float = 0.055,
    terminal_growth: float = 0.025,
    years: int = 10,
    wacc_override: float | None = None,
    growth_override: float | None = None,
    base: str = "latest",
) -> ScenarioSet:
    """Value the company under Bear / Base / Bull and blend by probability."""
    base_val = value_company(
        company, risk_free=risk_free, equity_risk_premium=equity_risk_premium,
        terminal_growth=terminal_growth, years=years, wacc_override=wacc_override,
        growth_override=growth_override, base=base,
    )
    inputs = scenario_inputs(base_val.growth_rates[0], base_val.rate, terminal_growth, base)

    valuations: dict[str, Valuation] = {}
    for s in inputs:
        if s.name == "Base":
            valuations["Base"] = base_val
            continue
        valuations[s.name] = value_company(
            company, terminal_growth=s.terminal_growth, years=years,
            wacc_override=s.wacc, growth_override=s.start_growth, base=s.base,
            growth_note=f"{s.name.lower()} scenario",
        )

    weighted = sum(s.probability * valuations[s.name].price_per_share for s in inputs)
    return ScenarioSet(
        company=company, inputs=inputs, valuations=valuations,
        weighted_value=weighted, weighted_upside=weighted / company.price - 1,
    )
