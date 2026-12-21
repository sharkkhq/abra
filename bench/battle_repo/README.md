# ledger

Event-sourced double-entry financial ledger, multi-currency formatter, reporting engine, and bank statement reconciliation CLI.

## Commands
- `python3 -m ledger trial-balance --ledger data/sample_journal.json`
- `python3 -m ledger export-csv --ledger data/sample_journal.json`
- `python3 -m ledger reconcile data/sample_bank.csv --ledger data/sample_journal.json --window 2`

## Documentation
- `docs/ARCHITECTURE.md` — package layout & invariants
- `docs/RECONCILIATION.md` — bank statement reconciliation matching rules & output schema

## Tests
```bash
python3 -m unittest discover -s tests -v
```
