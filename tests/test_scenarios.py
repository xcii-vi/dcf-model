"""Tests for scenarios.py: the bull/bear rules and the weighted value."""

import pytest

from scenarios import scenario_inputs, run_scenarios
from tests.test_valuation import fake_company


def by_name(inputs):
    return {s.name: s for s in inputs}


def test_scenario_shifts_for_a_normal_company():
    s = by_name(scenario_inputs(base_growth=0.10, base_wacc=0.09, base_tg=0.025))
    # growth +/- half of 10% = 5 pts
    assert s["Bear"].start_growth == pytest.approx(0.05)
    assert s["Bull"].start_growth == pytest.approx(0.15)
    # WACC +/- 1 pt
    assert s["Bear"].wacc == pytest.approx(0.10)
    assert s["Bull"].wacc == pytest.approx(0.08)
    # terminal growth 1.5% / 2.5% / 3.0%
    assert [s[n].terminal_growth for n in ("Bear", "Base", "Bull")] == pytest.approx([0.015, 0.025, 0.03])
    assert s["Bear"].base == "conservative"
    assert sum(x.probability for x in s.values()) == pytest.approx(1.0)


def test_low_growth_still_shifts_at_least_two_points():
    s = by_name(scenario_inputs(base_growth=0.01, base_wacc=0.09, base_tg=0.025))
    assert s["Bear"].start_growth == pytest.approx(-0.01)
    assert s["Bull"].start_growth == pytest.approx(0.03)


def test_bull_growth_capped_at_25_percent():
    s = by_name(scenario_inputs(base_growth=0.20, base_wacc=0.09, base_tg=0.025))
    assert s["Bull"].start_growth == pytest.approx(0.25)   # not 30%


def test_bull_wacc_kept_safely_above_terminal_growth():
    s = by_name(scenario_inputs(base_growth=0.05, base_wacc=0.05, base_tg=0.025))
    # 5% - 1 pt = 4% would sit only 1 pt above the 3% bull terminal growth -> held at 5%
    assert s["Bull"].wacc == pytest.approx(0.05)


def test_run_scenarios_orders_and_weights():
    result = run_scenarios(fake_company(fcf_history=[80.0, 90.0, 100.0]), wacc_override=0.10)
    bear, base, bull = (result.valuations[n].price_per_share for n in ("Bear", "Base", "Bull"))
    assert bear < base < bull
    assert result.weighted_value == pytest.approx(0.25 * bear + 0.5 * base + 0.25 * bull)
    assert result.weighted_upside == pytest.approx(result.weighted_value / 25.0 - 1)
