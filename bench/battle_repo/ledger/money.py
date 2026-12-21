"""Multi-currency minor-unit conversion and formatting."""

from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from ledger.errors import CurrencyError

# Official ISO-4217 minor-unit decimal exponents
CURRENCY_DECIMALS: dict[str, int] = {
    "USD": 2,
    "EUR": 2,
    "GBP": 2,
    "JPY": 0,
    "KRW": 0,
    "KWD": 3,
    "BHD": 3,
}

# BUG: hardcoded USD scale=100 used instead of CURRENCY_DECIMALS[currency]
DEFAULT_SCALE = 100


def currency_decimals(currency: str) -> int:
    code = currency.upper()
    if code not in CURRENCY_DECIMALS:
        raise CurrencyError(f"unsupported currency: {currency}")
    return CURRENCY_DECIMALS[code]


def currency_scale(currency: str) -> int:
    return 10 ** currency_decimals(currency)


def parse_major(amount_str: str, currency: str) -> int:
    """Parse a major-unit string (e.g. '12.34' USD, '500' JPY, '1.250' KWD) into integer minor units."""
    currency_decimals(currency)
    try:
        dec = Decimal(amount_str.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise CurrencyError(f"invalid amount {amount_str!r}") from exc
    if not dec.is_finite():
        raise CurrencyError(f"non-finite amount {amount_str!r}")
    # BUG: multiplies by hardcoded 100 instead of 10 ** decimals!
    scaled = (dec * Decimal(DEFAULT_SCALE)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(scaled)


def format_minor(minor: int, currency: str) -> str:
    """Format integer minor units as a major-unit string with exact currency decimal places."""
    currency_decimals(currency)
    # BUG: always divides by 100 and formats with 2 decimals, breaking JPY (0dp) and KWD (3dp)
    if minor == 0:
        return "0.00"
    sign = "-" if minor < 0 else ""
    amt = abs(minor)
    whole, frac = divmod(amt, DEFAULT_SCALE)
    return f"{sign}{whole}.{frac:02d}"
