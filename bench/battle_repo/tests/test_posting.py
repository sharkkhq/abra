import unittest
from ledger.errors import UnbalancedEntryError
from ledger.models import JournalEntry, Posting
from ledger.posting import compute_fee_minor, validate_entry_balanced


class TestPosting(unittest.TestCase):
    def test_balanced_validation(self):
        e = JournalEntry(
            entry_id="E1",
            date="2026-03-01",
            description="ok",
            postings=(Posting("a", 100, "USD"), Posting("b", -100, "USD")),
        )
        validate_entry_balanced(e)

    def test_unbalanced_raises(self):
        e = JournalEntry(
            entry_id="E2",
            date="2026-03-01",
            description="bad",
            postings=(Posting("a", 100, "USD"), Posting("b", -90, "USD")),
        )
        with self.assertRaises(UnbalancedEntryError):
            validate_entry_balanced(e)

    def test_compute_fee_minor_multi_currency(self):
        # 25 bps = 0.25%
        self.assertEqual(compute_fee_minor(10000, 25, "USD"), 25)
        # 1000 JPY at 15 bps = 1.5 -> HALF_UP = 2 JPY minor units (NOT 0.02*100!)
        self.assertEqual(compute_fee_minor(1000, 15, "JPY"), 2)
        # 500 JPY at 10 bps = 0.5 -> HALF_UP = 1 JPY
        self.assertEqual(compute_fee_minor(500, 10, "JPY"), 1)
        # 1000 KWD minor (1.000 KWD) at 15 bps = 1.5 -> HALF_UP = 2 fils (0.002 KWD)
        self.assertEqual(compute_fee_minor(1000, 15, "KWD"), 2)
        # 12345 KWD minor (12.345 KWD) at 33 bps = 40.7385 -> 41 fils
        self.assertEqual(compute_fee_minor(12345, 33, "KWD"), 41)
        self.assertEqual(compute_fee_minor(0, 25, "USD"), 0)


if __name__ == "__main__":
    unittest.main()
