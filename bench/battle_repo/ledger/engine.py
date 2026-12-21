"""Event-sourced LedgerEngine with batch posting and idempotency keys."""

from __future__ import annotations
from ledger.accounts import AccountBook
from ledger.errors import CurrencyError, InsufficientFundsError
from ledger.models import JournalEntry
from ledger.posting import validate_entry_balanced


class LedgerEngine:
    def __init__(self, book: AccountBook | None = None) -> None:
        self.book = book if book is not None else AccountBook()
        self._journal: list[JournalEntry] = []
        self._idempotency: dict[str, list[str]] = {}
        self.audit_log: list[str] = []

    @property
    def journal(self) -> tuple[JournalEntry, ...]:
        return tuple(self._journal)

    def post_batch(
        self,
        entries: list[JournalEntry],
        idempotency_key: str | None = None,
    ) -> list[str]:
        """Atomically post all entries in a batch.

        If ANY entry fails validation, currency check, or overdraft check,
        NONE of the entries may be appended and NO account balances may change,
        and `idempotency_key` must NOT be cached.
        """
        if idempotency_key is not None and idempotency_key in self._idempotency:
            return list(self._idempotency[idempotency_key])

        posted_ids: list[str] = []
        # BUG: records idempotency key early AND mutates balances / journal before validating later entries!
        if idempotency_key is not None:
            self._idempotency[idempotency_key] = posted_ids

        for entry in entries:
            validate_entry_balanced(entry)
            for p in entry.postings:
                acc = self.book.get(p.account_id)
                if acc.currency != p.currency.upper():
                    raise CurrencyError(
                        f"account {acc.account_id} is {acc.currency}, posting is {p.currency}"
                    )
                new_bal = acc.balance_minor + p.amount_minor
                if not acc.allow_overdraft and new_bal < 0:
                    raise InsufficientFundsError(
                        f"insufficient funds on {acc.account_id}: {acc.balance_minor} + {p.amount_minor} < 0"
                    )
                acc.balance_minor = new_bal
            self._journal.append(entry)
            posted_ids.append(entry.entry_id)
            self.audit_log.append(f"POST {entry.entry_id} ({len(entry.postings)} legs)")

        return list(posted_ids)
