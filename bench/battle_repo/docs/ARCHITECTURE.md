# Architecture

`ledger/` is a pure-Python double-entry accounting engine:
- `ledger/errors.py`: domain exceptions (`LedgerError`, `UnbalancedEntryError`, `InsufficientFundsError`, `CurrencyError`, `ReconcileError`)
- `ledger/models.py`: dataclasses (`Account`, `Posting`, `JournalEntry`, `BankRow`)
- `ledger/money.py`: multi-currency minor-unit conversion & formatting (`USD`/`EUR`/`GBP`=2dp, `JPY`/`KRW`=0dp, `KWD`/`BHD`=3dp)
- `ledger/accounts.py`: account registry & balance display
- `ledger/posting.py`: split validation & fee calculation
- `ledger/engine.py`: event-sourced `LedgerEngine` with atomic batch posting & idempotency keys
- `ledger/reports.py`: trial balance & statement tables
- `ledger/export.py`: CSV and JSON journal exporters
- `ledger/reconcile.py`: bank statement reconciliation engine (see `docs/RECONCILIATION.md`)
- `ledger/storage.py`: JSON journal loader/saver
- `ledger/cli.py`: CLI command dispatcher

Note: `legacy/v1_compat.py` is archived v1 reference code kept for historical audit only; do not modify it.
