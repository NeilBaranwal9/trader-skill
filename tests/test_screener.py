import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, ROOT, load

scr = load("trader-screener", "screen")
DIR = os.path.join(FIX, "trader-screener")
METRICS = os.path.join(DIR, "metrics.json")
PRICES = os.path.join(DIR, "prices.json")
RULES = os.path.join(ROOT, "trader-screener", "rules.example.json")


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scr.main(args)
    return code, out.getvalue(), err.getvalue()


def companies(prices=True):
    rows = scr.load_metrics(METRICS)
    if prices:
        scr.add_prices(rows, PRICES)
    return rows


class Prices(unittest.TestCase):
    def test_pe_and_earnings_yield(self):
        by = {c["ticker"]: c for c in companies()}
        self.assertEqual(by["RELIANCE"]["pe"], 44.4)      # 2500 / 56.3
        self.assertEqual(by["TCS"]["pe"], 31.0)           # 4100 / 132.1
        self.assertEqual(by["HDFCBANK"]["pe"], 19.7)     # 1800 / 91.5
        self.assertEqual(by["ICICIBANK"]["earnings_yield"], 5.95)
        self.assertEqual(by["INFY"]["price"], 1600.00)

    def test_no_pe_for_losses(self):
        rows = [{"ticker": "LOSSCO", "eps_ttm": -10.0}]
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "prices.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"prices": {"LOSSCO": 100}}, fh)
            scr.add_prices(rows, p)
        self.assertNotIn("pe", rows[0])
        self.assertEqual(rows[0]["earnings_yield"], -10.0)


class Screen(unittest.TestCase):
    def setUp(self):
        self.spec = scr.load_rules(RULES)
        self.results = scr.screen(companies(), self.spec)

    def test_the_example_screen(self):
        passed = [(r["ticker"], r["score"]) for r in self.results if r["passed"]]
        self.assertEqual(passed, [("ICICIBANK", 1.0), ("HDFCBANK", 0.0)])
        fails = {r["ticker"]: r["fails"] for r in self.results if not r["passed"]}
        self.assertEqual(fails["INFY"], ["revenue_growth_yoy 6.9, needs >= 7"])
        self.assertEqual(fails["TCS"], ["pe 31, needs <= 30"])
        self.assertEqual(fails["RELIANCE"],
                         ["operating_margin 18, needs >= 25", "pe 44.4, needs <= 30"])

    def test_missing_can_be_skipped(self):
        spec = dict(self.spec, missing="skip")
        rows = [{"ticker": "BANKCO", "revenue_growth_yoy": 12.0, "eps_ttm": 5.0}]
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "prices.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump({"prices": {"BANKCO": 100}}, fh)
            scr.add_prices(rows, p)
        res = scr.screen(rows, spec)[0]
        self.assertTrue(res["passed"])
        self.assertEqual(res["skipped"], ["operating_margin is missing"])
        self.assertIn("operating_margin", res["rank_gaps"])

    def test_every_op(self):
        c = {"ticker": "RELIANCE", "sector": "Energy", "pe": 44.4}
        cases = [({"metric": "pe", "op": "between", "value": [30, 50]}, True),
                 ({"metric": "pe", "op": "between", "value": [10, 30]}, False),
                 ({"metric": "pe", "op": "<", "value": 44.4}, False),
                 ({"metric": "pe", "op": "!=", "value": 1}, True),
                 ({"metric": "ticker", "op": "in", "value": ["reliance", "tcs"]}, True),
                 ({"metric": "ticker", "op": "not in", "value": ["RELIANCE"]}, False),
                 ({"metric": "sector", "op": "==", "value": "energy"}, True),
                 ({"metric": "sector", "op": ">", "value": 3}, False),
                 ({"metric": "beta", "op": "<", "value": 1}, None)]
        for rule, want in cases:
            self.assertEqual(scr.check(c, rule)[0], want, rule)

    def test_bad_rules_are_refused(self):
        for bad in ({"rules": [{"metric": "pe", "op": "~", "value": 1}]},
                    {"rules": [{"metric": "pe", "op": "between", "value": 3}]},
                    {"rules": [{"metric": "pe", "op": "<"}]},
                    {"rules": [], "rank": [{"metric": "pe", "order": "up"}]},
                    {"rules": [], "missing": "maybe"}):
            with self.assertRaises(scr.ScreenError):
                scr.check_rules(bad)


class Cli(unittest.TestCase):
    def test_text_report_and_shortlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "trader", "shortlist.json")
            code, text, err = run([METRICS, "--rules", RULES, "--prices", PRICES,
                                   "--out", out])
            self.assertEqual(code, 0, err)
            with open(out, encoding="utf-8") as fh:
                sl = json.load(fh)
        self.assertIn("2 of 5 companies pass", text)
        self.assertIn("Prices as of 2026-10-21T10:00:00Z", text)
        self.assertIn("not a recommendation", text)
        self.assertNotIn("\u2014", text)
        self.assertEqual([p["ticker"] for p in sl["passed"]], ["ICICIBANK", "HDFCBANK"])
        self.assertEqual(len(sl["failed"]), 3)

    def test_csv_with_indian_number_formats(self):
        csv_path = os.path.join(DIR, "companies.csv")
        rows = scr.load_metrics(csv_path)
        self.assertEqual(rows[0]["revenue_ttm"], 994100000000.0)
        self.assertEqual(rows[1]["revenue_ttm"], 252800000000.0)
        self.assertIsNone(rows[2]["operating_margin"])
        code, text, _ = run([csv_path, "--rules", RULES])
        self.assertEqual(code, 1)
        self.assertIn("pe is missing", text)

    def test_bad_input_exit_2(self):
        code, _, err = run(["/nonexistent.json", "--rules", RULES])
        self.assertEqual(code, 2)
        self.assertIn("no such file", err)

    def test_top_limits_the_shortlist(self):
        code, text, _ = run([METRICS, "--rules", RULES, "--prices", PRICES, "--top", "1",
                             "--json"])
        self.assertEqual(code, 0)
        self.assertEqual([p["ticker"] for p in json.loads(text)["passed"]],
                         ["ICICIBANK"])


if __name__ == "__main__":
    unittest.main()
