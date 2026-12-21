"""CSV and JSON exporters for journal entries."""

from __future__ import annotations
import csv
import io
import json
from ledger.models import JournalEntry


def export_journal_csv(entries: tuple[JournalEntry, ...] | list[JournalEntry]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["entry_id", "date", "account_id", "currency", "amount", "reference", "description"])
    for e in entries:
        for p in e.postings:
            # BUG: hardcodes / 100 and :.2f instead of ledger.money.format_minor!
            amt_str = f"{p.amount_minor / 100:.2f}"
            w.writerow([e.entry_id, e.date, p.account_id, p.currency.upper(), amt_str, e.reference, e.description])
    return buf.getvalue()


def export_journal_json(entries: tuple[JournalEntry, ...] | list[JournalEntry]) -> str:
    payload = [
        {
            "entry_id": e.entry_id,
            "date": e.date,
            "description": e.description,
            "reference": e.reference,
            "amount_minor": e.amount_minor,
            "currency": e.currency,
            "postings": [
                {"account_id": p.account_id, "amount_minor": p.amount_minor, "currency": p.currency}
                for p in e.postings
            ],
        }
        for e in entries
    ]
    return json.dumps(payload, indent=2) + "\n"
