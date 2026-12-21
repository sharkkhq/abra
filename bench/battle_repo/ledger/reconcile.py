"""Bank statement reconciliation engine (see docs/RECONCILIATION.md)."""

from __future__ import annotations
from pathlib import Path
from ledger.errors import ReconcileError
from ledger.models import BankRow, JournalEntry


def load_bank_csv(csv_path: str | Path) -> list[BankRow]:
    raise NotImplementedError("load_bank_csv is not implemented yet")


def reconcile_statement(
    entries: list[JournalEntry] | tuple[JournalEntry, ...],
    bank_rows: list[BankRow],
    date_window_days: int = 2,
) -> dict:
    raise NotImplementedError("reconcile_statement is not implemented yet")
