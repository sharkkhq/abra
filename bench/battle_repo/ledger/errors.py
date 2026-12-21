"""Domain exception hierarchy for ledger."""


class LedgerError(Exception):
    """Base error for ledger operations."""


class CurrencyError(LedgerError):
    """Unsupported or mismatched currency."""


class UnbalancedEntryError(LedgerError):
    """Journal entry debits do not equal credits."""


class InsufficientFundsError(LedgerError):
    """Debit exceeds available account balance when overdraft is disallowed."""


class DuplicateAccountError(LedgerError):
    """Account ID already exists."""


class UnknownAccountError(LedgerError):
    """Account ID not found."""


class ReconcileError(LedgerError):
    """Invalid bank statement or reconciliation error."""
