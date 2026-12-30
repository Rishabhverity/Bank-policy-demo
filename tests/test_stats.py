"""app.genai.stats: the workbook's Wilson formula, band verdicts and round rates."""

from __future__ import annotations

import math

import pytest

from app.genai import stats


def _workbook_wilson(p: float, n: int) -> tuple[float, float]:
    """HO-6.5.3 Results!B5:B6, written as the spreadsheet writes it."""
    z = 1.96
    lo = (p + z**2 / (2 * n) - z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))) / (1 + z**2 / n)
    hi = (p + z**2 / (2 * n) + z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))) / (1 + z**2 / n)
    return lo, hi


def test_solution_example_40_of_50():
    lower, upper = stats.wilson_interval(40, 50)
    assert (round(lower, 2), round(upper, 2)) == (0.67, 0.89)


@pytest.mark.parametrize("passes,n", [(0, 5), (5, 5), (3, 5), (12, 25), (49, 50), (1, 1)])
def test_matches_workbook_formula_and_stays_in_range(passes, n):
    lower, upper = stats.wilson_interval(passes, n)
    wl, wu = _workbook_wilson(passes / n, n)
    assert lower == pytest.approx(max(0.0, wl), abs=1e-12)
    assert upper == pytest.approx(min(1.0, wu), abs=1e-12)
    assert 0.0 <= lower <= passes / n <= upper <= 1.0


def test_no_runs_means_no_rate():
    assert stats.rate(0, 0) is None
    assert stats.wilson_interval(0, 0) is None
    assert stats.summary(0, 0) == {"n": 0, "passes": 0, "rate": None, "lower": None, "upper": None}


def test_passes_cannot_exceed_runs():
    with pytest.raises(ValueError):
        stats.rate(6, 5)


def test_band_verdict_edges():
    band = (0.67, 0.89)
    assert stats.band_verdict(0.66, band) == stats.BELOW
    assert stats.band_verdict(0.67, band) == stats.INSIDE
    assert stats.band_verdict(0.89, band) == stats.INSIDE
    assert stats.band_verdict(0.9, band) == stats.ABOVE
    assert stats.band_verdict(None, band) == ""
    assert stats.band_verdict(0.5, None) == ""


def test_round_rates_and_spread():
    grid = [
        ["Pass", "Pass", "Fail", None, "Pass"],
        ["Pass", "Fail", "Fail", None, "Pass"],
    ]
    rounds = stats.round_rates(grid)
    assert rounds == [1.0, 0.5, 0.0, None, 1.0]
    assert stats.spread(rounds) == (0.0, 1.0)
    assert stats.spread([None]) is None


def test_pct_rounds_half_up_like_excel():
    assert stats.pct(0.8) == "80%"
    assert stats.pct(None) == "—"
    # TEXT(x, "0%") rounds half away from zero; Python's round() would give 12% and 62%.
    assert stats.pct(0.125) == "13%"
    assert stats.pct(0.625) == "63%"
    assert stats.pct(0.005) == "1%"
    assert stats.pct(1 / 3) == "33%"
