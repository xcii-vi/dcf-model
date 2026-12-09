"""Tests for the web API (app.py), offline: Yahoo is replaced by fake companies."""

import io

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import app as web
from data import CompanyDataError
from tests.test_valuation import fake_company


@pytest.fixture
def client(monkeypatch):
    companies = {"AAA": fake_company(ticker="AAA", price=25.0),
                 "BBB": fake_company(ticker="BBB", price=10.0)}

    def fake_get(ticker):
        if ticker not in companies:
            raise CompanyDataError(f"No price found for '{ticker}'.")
        return companies[ticker]

    monkeypatch.setattr(web, "get_company", fake_get)
    return TestClient(web.app)


def test_value_returns_ranked_results_and_failures(client):
    r = client.get("/api/value", params={"tickers": "AAA, bbb,ZZZ", "wacc": 0.10})
    assert r.status_code == 200
    body = r.json()
    assert [x["ticker"] for x in body["results"]] == ["BBB", "AAA"]   # BBB cheaper -> more upside
    assert "ZZZ" in body["failures"]
    a = next(x for x in body["results"] if x["ticker"] == "AAA")
    assert [s["name"] for s in a["scenarios"]] == ["Bear", "Base", "Bull"]
    assert a["base"]["wacc"] == pytest.approx(0.10)
    assert len(a["base"]["grid"]["values"]) == 5
    # weighted value = 25/50/25 of the scenario values
    vals = [s["value_per_share"] for s in a["scenarios"]]
    assert a["weighted_value"] == pytest.approx(0.25 * vals[0] + 0.5 * vals[1] + 0.25 * vals[2])


def test_value_grid_has_no_nan(client):
    # terminal growth 4% with WACC 5%: some grid cells have rate <= g -> must become null, not NaN
    r = client.get("/api/value", params={"tickers": "AAA", "wacc": 0.05, "tg": 0.04})
    assert r.status_code == 200
    flat = [x for row in r.json()["results"][0]["base"]["grid"]["values"] for x in row]
    assert None in flat


@pytest.mark.parametrize("params", [
    {"tickers": ""},
    {"tickers": "A,B,C,D,E,F"},            # more than 5
    {"tickers": "AAPL;DROP"},              # not a ticker
    {"tickers": "AAA", "rf": 3},           # 300% risk-free
    {"tickers": "AAA", "base": "median"},
])
def test_bad_inputs_rejected(client, params):
    assert client.get("/api/value", params=params).status_code in (400, 422)


def test_all_failed_is_404(client):
    r = client.get("/api/value", params={"tickers": "ZZZ"})
    assert r.status_code == 404


def test_excel_download(client):
    r = client.get("/api/excel", params={"tickers": "AAA,BBB", "wacc": 0.10})
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Summary", "AAA", "BBB"]


def test_app_loads_from_any_working_directory(tmp_path):
    """Vercel may start the server from another folder: the app must still find frontend/."""
    import subprocess
    import sys
    from pathlib import Path

    project = Path(__file__).resolve().parent.parent
    code = f"import sys; sys.path.insert(0, {str(project)!r}); import app; print('loaded')"
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-500:]
    assert "loaded" in result.stdout
