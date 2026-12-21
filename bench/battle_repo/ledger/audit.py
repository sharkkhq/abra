"""Audit trail formatting helpers."""

from __future__ import annotations
from ledger.models import JournalEntry


def summarize_entry(entry: JournalEntry) -> str:
    return f"{entry.date} {entry.entry_id} [{entry.reference or '-'}] {entry.description} ({len(entry.postings)} legs)"
