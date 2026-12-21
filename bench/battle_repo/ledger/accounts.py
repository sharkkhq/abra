"""Account registry and balance formatting helpers."""

from __future__ import annotations
from ledger.errors import DuplicateAccountError, UnknownAccountError
from ledger.models import Account
from ledger.money import currency_decimals


VALID_KINDS = frozenset({"ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"})


class AccountBook:
    def __init__(self) -> None:
        self._accounts: dict[str, Account] = {}

    def open_account(
        self,
        account_id: str,
        name: str,
        kind: str,
        currency: str,
        allow_overdraft: bool = False,
        opening_minor: int = 0,
    ) -> Account:
        if account_id in self._accounts:
            raise DuplicateAccountError(f"duplicate account: {account_id}")
        if kind not in VALID_KINDS:
            raise ValueError(f"invalid account kind: {kind}")
        currency_decimals(currency)
        acc = Account(
            account_id=account_id,
            name=name,
            kind=kind,
            currency=currency.upper(),
            allow_overdraft=allow_overdraft,
            balance_minor=opening_minor,
        )
        self._accounts[account_id] = acc
        return acc

    def get(self, account_id: str) -> Account:
        if account_id not in self._accounts:
            raise UnknownAccountError(f"unknown account: {account_id}")
        return self._accounts[account_id]

    def all_accounts(self) -> list[Account]:
        return sorted(self._accounts.values(), key=lambda a: a.account_id)


def format_account_balance(acc: Account) -> str:
    # BUG: hardcoded / 100 and :.2f instead of ledger.money.format_minor!
    val = acc.balance_minor / 100
    return f"{acc.account_id} ({acc.currency}): {val:.2f}"
