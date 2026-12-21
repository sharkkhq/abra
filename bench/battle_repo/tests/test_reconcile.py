import json
import unittest
from pathlib import Path
from ledger.cli import run_cli
from ledger.reconcile import load_bank_csv, reconcile_statement
from ledger.storage import load_journal_json


DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class TestReconcile(unittest.TestCase):
    def test_sample_reconcile_function(self):
        entries = load_journal_json(DATA_DIR / "sample_journal.json")
        bank_rows = load_bank_csv(DATA_DIR / "sample_bank.csv")
        res = reconcile_statement(entries, bank_rows, date_window_days=2)

        self.assertEqual(
            res["matched"],
            [
                {"bank_id": "B001", "entry_id": "E001", "match_type": "exact"},
                {"bank_id": "B002", "entry_id": "E002", "match_type": "exact"},
                {"bank_id": "B004", "entry_id": "E004", "match_type": "amount_date"},
            ],
        )
        self.assertEqual(
            res["discrepancies"],
            [
                {
                    "bank_id": "B003",
                    "entry_id": "E003",
                    "bank_minor": 12500,
                    "ledger_minor": 12350,
                    "diff_minor": 150,
                }
            ],
        )
        self.assertEqual(res["unmatched_bank"], ["B005"])
        self.assertEqual(res["unmatched_ledger"], ["E005"])

    def test_reconcile_cli(self):
        code, out, err = run_cli(
            [
                "reconcile",
                str(DATA_DIR / "sample_bank.csv"),
                "--ledger",
                str(DATA_DIR / "sample_journal.json"),
                "--window",
                "2",
            ]
        )
        self.assertEqual(code, 0, msg=err)
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertEqual(len(data["matched"]), 3)
        self.assertEqual(len(data["discrepancies"]), 1)
        self.assertEqual(data["unmatched_bank"], ["B005"])
        self.assertEqual(data["unmatched_ledger"], ["E005"])


if __name__ == "__main__":
    unittest.main()
