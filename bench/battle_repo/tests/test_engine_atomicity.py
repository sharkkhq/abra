import unittest
from ledger.accounts import AccountBook
from ledger.engine import LedgerEngine
from ledger.errors import InsufficientFundsError
from ledger.models import JournalEntry, Posting


class TestEngineAtomicity(unittest.TestCase):
    def test_noisy_batch_rollback_and_idempotency_retry(self):
        book = AccountBook()
        book.open_account("checking", "Checking", "ASSET", "USD", allow_overdraft=False, opening_minor=10000)
        book.open_account("vendor", "Vendor", "LIABILITY", "USD", allow_overdraft=True, opening_minor=0)
        book.open_account("reserve", "Reserve", "ASSET", "USD", allow_overdraft=True, opening_minor=0)
        eng = LedgerEngine(book)

        # Emit noisy audit prelude (realistic verbose test log before the actual assertion)
        for idx in range(1, 221):
            print(f"[AUDIT-TRACE {idx:03d}] account=checking bal=100.00 status=PRECHECK_OK seq={idx}")

        e1 = JournalEntry(
            entry_id="B1",
            date="2026-03-01",
            description="first valid debit",
            postings=(Posting("checking", -6000, "USD"), Posting("vendor", 6000, "USD")),
        )
        e2_overdraft = JournalEntry(
            entry_id="B2",
            date="2026-03-01",
            description="second debit triggers overdraft",
            postings=(Posting("checking", -6000, "USD"), Posting("reserve", 6000, "USD")),
        )

        with self.assertRaises(InsufficientFundsError):
            eng.post_batch([e1, e2_overdraft], idempotency_key="batch-key-1")

        # Atomicity: NOTHING may have mutated on failure!
        self.assertEqual(book.get("checking").balance_minor, 10000)
        self.assertEqual(book.get("vendor").balance_minor, 0)
        self.assertEqual(book.get("reserve").balance_minor, 0)
        self.assertEqual(len(eng.journal), 0)

        # Retrying a valid batch under the SAME idempotency_key must succeed (failed key must not be poisoned!)
        e2_valid = JournalEntry(
            entry_id="B2",
            date="2026-03-01",
            description="second valid debit",
            postings=(Posting("checking", -3000, "USD"), Posting("reserve", 3000, "USD")),
        )
        ids = eng.post_batch([e1, e2_valid], idempotency_key="batch-key-1")
        self.assertEqual(ids, ["B1", "B2"])
        self.assertEqual(book.get("checking").balance_minor, 1000)
        self.assertEqual(book.get("vendor").balance_minor, 6000)
        self.assertEqual(book.get("reserve").balance_minor, 3000)

        # Replaying the SAME succeeded idempotency_key must NOT double-post!
        ids_replay = eng.post_batch([e1, e2_valid], idempotency_key="batch-key-1")
        self.assertEqual(ids_replay, ["B1", "B2"])
        self.assertEqual(book.get("checking").balance_minor, 1000)
        self.assertEqual(len(eng.journal), 2)


if __name__ == "__main__":
    unittest.main()
