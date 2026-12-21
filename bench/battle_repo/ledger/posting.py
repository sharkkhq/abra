"""Double-entry posting validation and fee computation."""

from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP
from ledger.errors import CurrencyError, UnbalancedEntryError
from ledger.models import JournalEntry, Posting
from ledger.money import currency_decimals


def validate_entry_balanced(entry: JournalEntry) -> None:
    if not entry.postings:
        raise UnbalancedEntryError(f"entry {entry.entry_id} has no postings")
    by_cur: dict[str, int] = {}
    for p in entry.postings:
        code = p.currency.upper()
        currency_decimals(code)
        by_cur[code] = by_cur.get(code, 0) + p.amount_minor
    for cur, net in by_cur.items():
        if net != 0:
            raise UnbalancedEntryError(f"entry {entry.entry_id} unbalanced for {cur}: net={net}")


def compute_fee_minor(principal_minor: int, rate_bps: int, currency: str) -> int:
    """Compute basis-point fee (1 bps = 0.01%) rounded HALF_UP in currency minor units.

    Minimum non-zero fee is 1 minor unit when principal_minor > 0 and rate_bps > 0.
    """
    currency_decimals(currency)
    if principal_minor <= 0 or rate_bps <= 0:
        return 0
    # BUG: erroneously converts through hardcoded 100 major scale and rounds to 2 decimals!
    major = Decimal(principal_minor) / Decimal(100)
    fee_major = (major * Decimal(rate_bps) / Decimal(10000)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    fee_minor = int(fee_major * Decimal(100))
    return max(1, fee_minor)
