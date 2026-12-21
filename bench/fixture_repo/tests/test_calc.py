import json
import unittest
from calc.parser import CalcError, evaluate, format_number
from calc.cli import run_cli


class TestParser(unittest.TestCase):
    def test_basic_arithmetic(self):
        self.assertEqual(evaluate("2 + 3 * 4"), 14.0)
        self.assertEqual(evaluate("(2 + 3) * 4"), 20.0)
        self.assertAlmostEqual(evaluate("10 / 4"), 2.5)
        self.assertEqual(evaluate("17 % 5"), 2.0)

    def test_power_right_associative(self):
        self.assertEqual(evaluate("2 ** 3 ** 2"), 512.0)

    def test_unary_precedence_with_power(self):
        self.assertEqual(evaluate("-2 ** 2"), -4.0)
        self.assertEqual(evaluate("(-2) ** 2"), 4.0)
        self.assertEqual(evaluate("2 ** -3"), 0.125)
        self.assertEqual(evaluate("--5"), 5.0)

    def test_division_by_zero_raises_calc_error(self):
        with self.assertRaises(CalcError) as ctx:
            evaluate("10 / (3 - 3)")
        self.assertIn("division by zero", str(ctx.exception).lower())

    def test_format_number(self):
        self.assertEqual(format_number(4.0), "4")
        self.assertEqual(format_number(-0.0), "0")
        self.assertEqual(format_number(2.5), "2.5")
        self.assertEqual(format_number(1.0 / 3.0), "0.333333")


class TestCli(unittest.TestCase):
    def test_eval_cli(self):
        code, out, err = run_cli(["eval", "2 ** 3 ** 2 - 12"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "500")
        self.assertEqual(err, "")

    def test_eval_div_zero_cli(self):
        code, out, err = run_cli(["eval", "1 / 0"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("division by zero", err.lower())

    def test_stats_odd(self):
        code, out, err = run_cli(["stats", "10", "20", "30", "40", "50"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertEqual(data["count"], 5)
        self.assertAlmostEqual(data["mean"], 30.0)
        self.assertAlmostEqual(data["median"], 30.0)
        self.assertAlmostEqual(data["p95"], 50.0)

    def test_stats_even_and_p95(self):
        vals = [str(i) for i in range(1, 21)]
        code, out, err = run_cli(["stats", *vals])
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["count"], 20)
        self.assertAlmostEqual(data["mean"], 10.5)
        self.assertAlmostEqual(data["median"], 10.5)
        self.assertAlmostEqual(data["p95"], 19.0)

    def test_stats_errors(self):
        code, _, err = run_cli(["stats"])
        self.assertEqual(code, 1)
        self.assertIn("error:", err.lower())
        code2, _, err2 = run_cli(["stats", "10", "abc"])
        self.assertEqual(code2, 1)
        self.assertIn("error:", err2.lower())


if __name__ == "__main__":
    unittest.main()
