"""Pass rates, Wilson intervals and band verdicts for the repeated-run exercises.

Pure functions with no database access, so any exercise can use them (HO-6.5.1,
HO-6.5.3, HO-6.5.4, and HO-5.5.2 for the lower end of its precision interval). The
formulas are the Input A workbook's own (HO-6.5.3 Results!B5:B6, HO-6.5.4 Results!E:G).
"""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Sequence

Z95 = 1.96

BELOW = "Below: robustness finding"
INSIDE = "Inside: stable"
ABOVE = "Above"


def rate(passes: int, n: int) -> float | None:
    """passes / n, or None when nothing was run."""
    if n <= 0:
        return None
    if not 0 <= passes <= n:
        raise ValueError("passes must be between 0 and n")
    return passes / n


def wilson_interval(passes: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval for a pass rate; None when n == 0.

    Same as the workbook: (p + z²/2n ± z·√(p(1−p)/n + z²/4n²)) / (1 + z²/n).
    40 passes in 50 runs gives 0.67 to 0.89 (HO-6.5.3 solution §3).
    """
    p = rate(passes, n)
    if p is None:
        return None
    z2 = z * z
    centre = p + z2 / (2 * n)
    spread = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    denom = 1 + z2 / n
    lower = max(0.0, (centre - spread) / denom)
    upper = min(1.0, (centre + spread) / denom)
    return lower, upper


def band_verdict(value: float | None, band: tuple[float, float] | None) -> str:
    """HO-6.5.4 Results!G: below the band is a finding, inside is stable. "" if unknown."""
    if value is None or band is None:
        return ""
    lower, upper = band
    if value < lower:
        return BELOW
    if value > upper:
        return ABOVE
    return INSIDE


def round_rates(grid: Sequence[Sequence[str | None]], rounds: int = 5) -> list[float | None]:
    """Pass rate per round (column) across questions, as HO-6.5.3 Results!B7:B11.

    grid rows are questions, columns are Run 1..rounds holding "Pass", "Fail" or None.
    A round with no scored run gives None.
    """
    out: list[float | None] = []
    for col in range(rounds):
        cells = [row[col] for row in grid if col < len(row) and row[col]]
        out.append(rate(sum(1 for c in cells if c == "Pass"), len(cells)) if cells else None)
    return out


def spread(values: Iterable[float | None]) -> tuple[float, float] | None:
    """(min, max) of the known values; None when there are none."""
    known = [v for v in values if v is not None]
    if not known:
        return None
    return min(known), max(known)


def summary(passes: int, n: int) -> dict:
    """n, passes, rate and Wilson bounds together: every rate shown carries its n."""
    interval = wilson_interval(passes, n)
    return {
        "n": n,
        "passes": passes,
        "rate": rate(passes, n),
        "lower": interval[0] if interval else None,
        "upper": interval[1] if interval else None,
    }


def pct(value: float | None) -> str:
    """0.8 → "80%", rounding half away from zero as Excel's TEXT(x, "0%") does
    (0.125 → "13%", not Python's half-to-even "12%"); "—" when unknown."""
    if value is None:
        return "—"
    whole = Decimal(repr(value)) * 100
    return f"{whole.quantize(Decimal('1'), rounding=ROUND_HALF_UP)}%"
