"""Static FX reference helpers (informational rates)."""

from __future__ import annotations

FX_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "JPY": 0.0067,
    "KRW": 0.00073,
    "KWD": 3.25,
    "BHD": 2.65,
}


def indicative_usd(major: float, currency: str) -> float:
    return major * FX_TO_USD[currency.upper()]
