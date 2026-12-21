"""Financial reporting: trial balance and summary tables."""

from __future__ import annotations
from ledger.accounts import AccountBook


def trial_balance_rows(book: AccountBook) -> list[dict]:
    rows: list[dict] = []
    for acc in book.all_accounts():
        # BUG: hardcodes / 100 and :.2f instead of ledger.money.format_minor!
        formatted = f"{acc.balance_minor / 100:.2f}"
        rows.append(
            {
                "account_id": acc.account_id,
                "name": acc.name,
                "kind": acc.kind,
                "currency": acc.currency,
                "balance_minor": acc.balance_minor,
                "balance": formatted,
            }
        )
    return rows


def render_trial_balance(book: AccountBook) -> str:
    lines = ["ACCOUNT | KIND | CCY | BALANCE"]
    for row in trial_balance_rows(book):
        lines.append(f"{row['account_id']} | {row['kind']} | {row['currency']} | {row['balance']}")
    return "\n".join(lines) + "\n"
