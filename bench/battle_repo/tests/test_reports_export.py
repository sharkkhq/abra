import unittest
from ledger.accounts import AccountBook, format_account_balance
from ledger.export import export_journal_csv
from ledger.models import JournalEntry, Posting
from ledger.reports import trial_balance_rows


class TestReportsAndExport(unittest.TestCase):
    def test_account_and_trial_balance_multi_currency(self):
        book = AccountBook()
        a_usd = book.open_account("cash-usd", "Cash USD", "ASSET", "USD", opening_minor=12550)
        a_jpy = book.open_account("cash-jpy", "Cash JPY", "ASSET", "JPY", opening_minor=5000)
        a_kwd = book.open_account("cash-kwd", "Cash KWD", "ASSET", "KWD", opening_minor=12500)

        self.assertEqual(format_account_balance(a_usd), "cash-usd (USD): 125.50")
        self.assertEqual(format_account_balance(a_jpy), "cash-jpy (JPY): 5000")
        self.assertEqual(format_account_balance(a_kwd), "cash-kwd (KWD): 12.500")

        by_id = {r["account_id"]: r["balance"] for r in trial_balance_rows(book)}
        self.assertEqual(by_id["cash-usd"], "125.50")
        self.assertEqual(by_id["cash-jpy"], "5000")
        self.assertEqual(by_id["cash-kwd"], "12.500")

    def test_export_journal_csv_multi_currency(self):
        entries = [
            JournalEntry(
                entry_id="E1",
                date="2026-03-03",
                description="tokyo",
                reference="INV-2",
                postings=(Posting("cash-jpy", 5000, "JPY"), Posting("ar-jpy", -5000, "JPY")),
            ),
            JournalEntry(
                entry_id="E2",
                date="2026-03-04",
                description="kuwait",
                reference="INV-3",
                postings=(Posting("cash-kwd", 12500, "KWD"), Posting("ar-kwd", -12500, "KWD")),
            ),
        ]
        csv_text = export_journal_csv(entries)
        self.assertIn("E1,2026-03-03,cash-jpy,JPY,5000,INV-2,tokyo", csv_text)
        self.assertIn("E1,2026-03-03,ar-jpy,JPY,-5000,INV-2,tokyo", csv_text)
        self.assertIn("E2,2026-03-04,cash-kwd,KWD,12.500,INV-3,kuwait", csv_text)
        self.assertIn("E2,2026-03-04,ar-kwd,KWD,-12.500,INV-3,kuwait", csv_text)


if __name__ == "__main__":
    unittest.main()
