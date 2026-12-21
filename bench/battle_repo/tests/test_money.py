import unittest
from ledger.errors import CurrencyError
from ledger.money import currency_decimals, format_minor, parse_major


class TestMoney(unittest.TestCase):
    def test_usd_2dp(self):
        self.assertEqual(parse_major("125.50", "USD"), 12550)
        self.assertEqual(format_minor(12550, "USD"), "125.50")
        self.assertEqual(format_minor(-5, "USD"), "-0.05")
        self.assertEqual(format_minor(0, "USD"), "0.00")

    def test_jpy_0dp(self):
        self.assertEqual(currency_decimals("JPY"), 0)
        self.assertEqual(parse_major("5000", "JPY"), 5000)
        self.assertEqual(format_minor(5000, "JPY"), "5000")
        self.assertEqual(format_minor(-250, "JPY"), "-250")
        self.assertEqual(format_minor(0, "JPY"), "0")

    def test_kwd_3dp(self):
        self.assertEqual(currency_decimals("KWD"), 3)
        self.assertEqual(parse_major("12.500", "KWD"), 12500)
        self.assertEqual(parse_major("1.005", "KWD"), 1005)
        self.assertEqual(format_minor(12500, "KWD"), "12.500")
        self.assertEqual(format_minor(-5, "KWD"), "-0.005")
        self.assertEqual(format_minor(0, "KWD"), "0.000")

    def test_unsupported_currency(self):
        with self.assertRaises(CurrencyError):
            parse_major("10", "ZZZ")


if __name__ == "__main__":
    unittest.main()
