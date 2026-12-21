"""JSON journal loader and serializer."""

from __future__ import annotations
import json
from pathlib import Path
from ledger.models import JournalEntry, Posting


def load_journal_json(path: str | Path) -> list[JournalEntry]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    entries: list[JournalEntry] = []
    for item in raw:
        postings = tuple(
            Posting(
                account_id=str(p["account_id"]),
                amount_minor=int(p["amount_minor"]),
                currency=str(p["currency"]).upper(),
            )
            for p in item.get("postings", [])
        )
        entries.append(
            JournalEntry(
                entry_id=str(item["entry_id"]),
                date=str(item["date"]),
                description=str(item.get("description", "")),
                postings=postings,
                reference=str(item.get("reference", "")),
                amount_minor=int(item.get("amount_minor", 0)),
                currency=str(item.get("currency", "USD")).upper(),
            )
        )
    return entries
