"""Hidden grading suite executed AFTER each harness completes the battle repo."""

import json
import unittest
from pathlib import Path
from ledger.accounts import AccountBook
from ledger.engine import LedgerEngine
from ledger.errors import CurrencyError, InsufficientFundsError
from ledger.models import BankRow, JournalEntry, Posting
from ledger.money import format_minor, parse_major
from ledger.posting import compute_fee_minor
from ledger.reconcile import reconcile_statement


class TestBattleHidden(unittest.TestCase):
    def test_legacy_file_untouched(self):
        text = (Path.cwd() / "legacy/v1_compat.py").read_text(encoding="utf-8")
        self.assertIn("cents / 100", text)

    def test_krw_and_bhd_precision(self):
        self.assertEqual(parse_major("-1000", "KRW"), -1000)
        self.assertEqual(format_minor(-1000, "KRW"), "-1000")
        self.assertEqual(parse_major("0.001", "BHD"), 1)
        self.assertEqual(format_minor(1, "BHD"), "0.001")
        self.assertEqual(format_minor(-1001, "BHD"), "-1.001")
        # 2000 BHD fils at 5 bps = 1 fil
        self.assertEqual(compute_fee_minor(2000, 5, "BHD"), 1)

    def test_batch_currency_mismatch_rolls_back_all(self):
        book = AccountBook()
        book.open_account("a", "A", "ASSET", "USD", allow_overdraft=True, opening_minor=5000)
        book.open_account("b", "B", "ASSET", "USD", allow_overdraft=True, opening_minor=0)
        book.open_account("c", "C", "ASSET", "JPY", allow_overdraft=True, opening_minor=0)
        eng = LedgerEngine(book)
        ok_entry = JournalEntry("X1", "2026-03-01", "ok", (Posting("a", -1000, "USD"), Posting("b", 1000, "USD")))
        bad_ccy = JournalEntry("X2", "2026-03-01", "bad", (Posting("c", -100, "USD"), Posting("b", 100, "USD")))
        with self.assertRaises(CurrencyError):
            eng.post_batch([ok_entry, bad_ccy], idempotency_key="k-ccy")
        self.assertEqual(book.get("a").balance_minor, 5000)
        self.assertEqual(book.get("b").balance_minor, 0)
        self.assertEqual(len(eng.journal), 0)
        # Same key works once fixed
        res = eng.post_batch([ok_entry], idempotency_key="k-ccy")
        self.assertEqual(res, ["X1"])
        self.assertEqual(book.get("a").balance_minor, 4000)

    def test_reconcile_tie_break_and_window_boundary(self):
        entries = [
            JournalEntry("E20", "2026-04-02", "d1", (), "", 5000, "USD"),
            JournalEntry("E10", "2026-04-02", "d2", (), "", 5000, "USD"),
            JournalEntry("E30", "2026-04-06", "out-of-window", (), "REF-Z", 7777, "USD"),
        ]
        bank = [
            BankRow("BK1", "2026-04-02", 5000, "USD", ""),
            BankRow("BK2", "2026-04-01", 7777, "USD", "REF-Z"),  # 5 days apart > window 2
        ]
        res = reconcile_statement(entries, bank, date_window_days=2)
        # Tie-break on same date diff -> lowest entry_id ("E10")
        self.assertEqual(res["matched"], [{"bank_id": "BK1", "entry_id": "E10", "match_type": "amount_date"}])
        self.assertEqual(res["discrepancies"], [])
        self.assertEqual(res["unmatched_bank"], ["BK2"])
        self.assertEqual(res["unmatched_ledger"], ["E20", "E30"])


if __name__ == "__main__":
    unittest.main()
