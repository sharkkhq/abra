"""Core immutable domain dataclasses for ledger."""

from __future__ import annotations
from dataclasses import dataclass, field


@dataclass
class Account:
    account_id: str
    name: str
    kind: str  # ASSET, LIABILITY, EQUITY, REVENUE, EXPENSE
    currency: str
    allow_overdraft: bool = False
    balance_minor: int = 0


@dataclass(frozen=True)
class Posting:
    account_id: str
    amount_minor: int  # positive = debit, negative = credit
    currency: str


@dataclass(frozen=True)
class JournalEntry:
    entry_id: str
    date: str  # YYYY-MM-DD
    description: str
    postings: tuple[Posting, ...]
    reference: str = ""
    amount_minor: int = 0  # net positive principal amount for reconciliation convenience
    currency: str = "USD"


@dataclass(frozen=True)
class BankRow:
    tx_id: str
    date: str  # YYYY-MM-DD
    amount_minor: int
    currency: str
    reference: str = ""
