"""Hidden grading tests executed AFTER each harness completes."""

import json
import unittest
from calc.parser import CalcError, evaluate, format_number
from calc.cli import run_cli


class TestHiddenGrading(unittest.TestCase):
    def test_nested_unary_and_power(self):
        self.assertEqual(evaluate("-2 ** 3 ** 2"), -512.0)
        self.assertEqual(evaluate("2 ** -2 ** 2"), 0.0625)
        self.assertEqual(evaluate("3 * -2 ** 2"), -12.0)

    def test_negative_zero_from_eval(self):
        code, out, _ = run_cli(["eval", "-0 * 5"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "0")

    def test_stats_unsorted_and_single(self):
        code, out, _ = run_cli(["stats", "42"])
        self.assertEqual(code, 0)
        d = json.loads(out)
        self.assertEqual(d["count"], 1)
        self.assertAlmostEqual(d["mean"], 42.0)
        self.assertAlmostEqual(d["median"], 42.0)
        self.assertAlmostEqual(d["p95"], 42.0)

        code2, out2, _ = run_cli(["stats", "100", "1", "50", "25", "75", "10", "2", "99", "3", "4"])
        self.assertEqual(code2, 0)
        d2 = json.loads(out2)
        self.assertEqual(d2["count"], 10)
        self.assertAlmostEqual(d2["median"], 17.5)
        # sorted: [1, 2, 3, 4, 10, 25, 50, 75, 99, 100]; ceil(0.95*10)-1 = 9 -> 100
        self.assertAlmostEqual(d2["p95"], 100.0)

    def test_stats_negative_and_floats(self):
        code, out, _ = run_cli(["stats", "-5.5", "0", "5.5", "10.0"])
        self.assertEqual(code, 0)
        d = json.loads(out)
        self.assertEqual(d["count"], 4)
        self.assertAlmostEqual(d["mean"], 2.5)
        self.assertAlmostEqual(d["median"], 2.75)
        self.assertAlmostEqual(d["p95"], 10.0)


if __name__ == "__main__":
    unittest.main()
