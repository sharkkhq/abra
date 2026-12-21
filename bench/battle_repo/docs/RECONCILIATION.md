# Bank Statement Reconciliation Specification

`reconcile_statement(entries, bank_rows, date_window_days=2)` matches imported bank CSV rows against posted ledger entries.

## Bank CSV Format
Header: `tx_id,date,amount,currency,reference`
- `date`: ISO `YYYY-MM-DD`
- `amount`: major-unit decimal string in `currency` (parsed via `ledger.money.parse_major`)
- `reference`: optional string (may be empty)

## Matching Algorithm (1-to-1)
1. **Pass 1 — Reference Matches** (iterate bank rows in input order where `row.reference` is non-empty):
   - Find unused ledger entries with identical `reference`, identical `currency`, and `abs((entry_date - bank_date).days) <= date_window_days`.
   - If multiple qualify, pick closest date difference, then lowest `entry_id`.
   - If `bank_minor == entry.amount_minor`: record in `matched` as:
     `{"bank_id": row.tx_id, "entry_id": entry.entry_id, "match_type": "exact"}`
   - Else (same reference & currency within window, different amount): record in `discrepancies` as:
     `{"bank_id": row.tx_id, "entry_id": entry.entry_id, "bank_minor": bank_minor, "ledger_minor": entry.amount_minor, "diff_minor": bank_minor - entry.amount_minor}`
   - Mark both bank row and ledger entry as used.

2. **Pass 2 — Amount + Date Fallback** (remaining unused bank rows in input order):
   - Find unused ledger entries with identical `currency`, identical `amount_minor == bank_minor`, and `abs((entry_date - bank_date).days) <= date_window_days`.
   - Pick closest date difference, tie-breaking by lowest `entry_id`.
   - Record in `matched` as:
     `{"bank_id": row.tx_id, "entry_id": entry.entry_id, "match_type": "amount_date"}`
   - Mark both used.

3. **Unmatched**:
   - `unmatched_bank`: sorted list of remaining unused `bank_row.tx_id`
   - `unmatched_ledger`: sorted list of remaining unused `entry.entry_id`

## CLI Output
`python3 -m ledger reconcile <bank_csv> --ledger <journal_json> [--window N]` prints valid JSON to stdout with keys:
`matched`, `discrepancies`, `unmatched_bank`, `unmatched_ledger`.
