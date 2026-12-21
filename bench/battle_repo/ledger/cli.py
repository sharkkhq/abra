"""CLI dispatcher for ledger."""

from __future__ import annotations
import json
import sys
from ledger.accounts import AccountBook
from ledger.engine import LedgerEngine
from ledger.errors import LedgerError
from ledger.export import export_journal_csv
from ledger.reconcile import load_bank_csv, reconcile_statement
from ledger.reports import render_trial_balance
from ledger.storage import load_journal_json


def _opt_value(args: list[str], flag: str) -> str | None:
    for i, tok in enumerate(args):
        if tok == flag and i + 1 < len(args):
            return args[i + 1]
    return None


def run_cli(argv: list[str]) -> tuple[int, str, str]:
    if not argv:
        return 2, "", "usage: ledger <trial-balance|export-csv|reconcile> ...\n"
    cmd = argv[0]
    rest = argv[1:]
    if cmd == "export-csv":
        jpath = _opt_value(rest, "--ledger")
        if not jpath:
            return 2, "", "error: --ledger <path> is required\n"
        try:
            entries = load_journal_json(jpath)
            return 0, export_journal_csv(entries), ""
        except (OSError, ValueError, LedgerError) as exc:
            return 1, "", f"error: {exc}\n"

    if cmd == "trial-balance":
        jpath = _opt_value(rest, "--ledger")
        if not jpath:
            return 2, "", "error: --ledger <path> is required\n"
        try:
            entries = load_journal_json(jpath)
            book = AccountBook()
            seen: set[str] = set()
            for e in entries:
                for p in e.postings:
                    if p.account_id not in seen:
                        seen.add(p.account_id)
                        book.open_account(p.account_id, p.account_id, "ASSET", p.currency, allow_overdraft=True)
            eng = LedgerEngine(book)
            eng.post_batch(entries)
            return 0, render_trial_balance(book), ""
        except (OSError, ValueError, LedgerError) as exc:
            return 1, "", f"error: {exc}\n"

    # TODO: implement `reconcile <bank_csv> --ledger <journal_json> [--window N]`
    # returning JSON with keys: matched, discrepancies, unmatched_bank, unmatched_ledger
    return 2, "", f"unknown command: {cmd}\n"


def main() -> int:
    code, out, err = run_cli(sys.argv[1:])
    if out:
        sys.stdout.write(out)
    if err:
        sys.stderr.write(err)
    return code
