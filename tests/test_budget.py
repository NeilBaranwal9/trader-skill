import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

size = load("trader-budget", "size")

CFG = os.path.join(ROOT, "trader-budget", "config.example.json")
TARGETS = os.path.join(ROOT, "trader-budget", "targets.example.json")
PRICES = os.path.join(FIX, "trader-alerts", "prices-reel.json")
REEL = {"RELIANCE": 125000, "TCS": 118900, "HDFCBANK": 88200, "ICICIBANK": 68200,
        "INFY": 49600}
PRICES_MAP = {"RELIANCE": 2500.00, "TCS": 4100.00, "HDFCBANK": 1800.00,
              "INFY": 1600.00, "ICICIBANK": 1100.00}


def cfg(**over):
    with open(CFG, encoding="utf-8") as fh:
        c = json.load(fh)
    c.update(over)
    return c


def rows(path=TARGETS):
    with open(path, encoding="utf-8") as fh:
        return size.parse_weights(json.load(fh))


def rupees(result):
    return {p["ticker"]: p["inr"] for p in result["positions"]}


def shares(result):
    return {p["ticker"]: p["shares"] for p in result["positions"]}


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = size.main(argv)
    return code, out.getvalue(), err.getvalue()


class TheReel(unittest.TestCase):
    """Rs 5,00,000, 10% cash, 25% cap, whole shares only."""

    def check_reel(self, r):
        self.assertEqual(rupees(r), REEL)
        self.assertEqual(shares(r), {"RELIANCE": 50, "TCS": 29, "HDFCBANK": 49,
                                      "ICICIBANK": 62, "INFY": 31})
        self.assertEqual(r["cash_buffer"], 50000)
        self.assertEqual(r["invested"], 449900)
        self.assertEqual(r["idle"], 100)
        self.assertEqual(r["cap"], 125000)
        self.assertTrue(r["whole_shares"])
        self.assertEqual(r["currency"], "INR")
        self.assertEqual(r["exchange"], "NSE")
        self.assertEqual([p["ticker"] for p in r["positions"] if p["capped"]],
                         ["RELIANCE"])

    def test_from_the_targets_file(self):
        self.check_reel(size.size(rows(), cfg(), prices=PRICES_MAP))

    def test_from_inline_weights(self):
        w = size.parse_weights(size.weights_from_arg(
            "RELIANCE=34.1,TCS=23.97,HDFCBANK=17.97,ICICIBANK=13.69,INFY=10.27"))
        self.check_reel(size.size(w, cfg(), prices=PRICES_MAP))

    def test_every_quantity_is_a_whole_number(self):
        r = size.size(rows(), cfg(), prices=PRICES_MAP)
        for p in r["positions"]:
            self.assertIsInstance(p["shares"], int)
            self.assertEqual(p["inr"], round(p["shares"] * p["price"], 2))
            self.assertLessEqual(p["inr"], 125000)
        self.assertEqual(r["invested"] + r["idle"], r["investable"])

    def test_orders_are_indian_broker_shaped(self):
        r = size.size(rows(), cfg(), prices=PRICES_MAP)
        orders = size.orders_from(r, "Damani net buys")
        self.assertEqual(orders[0], {"symbol": "RELIANCE", "exchange": "NSE",
                                     "side": "buy", "qty": "50", "product": "CNC",
                                     "type": "market", "time_in_force": "day",
                                     "why": orders[0]["why"]})
        self.assertIn("capped at 25%", orders[0]["why"])
        for o in orders:
            self.assertIsInstance(o["qty"], str)
            self.assertEqual(o["qty"], str(int(o["qty"])))
            self.assertEqual(o["product"], "CNC")
            self.assertNotIn("notional", o)
        self.assertEqual([o["qty"] for o in orders], ["50", "29", "49", "62", "31"])

    def test_report_is_in_rupees(self):
        r = size.size(rows(), cfg(), prices=PRICES_MAP)
        text = size.report(r, size.orders_from(r))
        self.assertIn("\u20b91,25,000", text)
        self.assertIn("\u20b950,000", text)
        self.assertIn("capped at 25%", text)
        self.assertIn("left idle", text)
        self.assertIn("not financial advice", text)


class WholeSharesOnly(unittest.TestCase):
    def test_fractional_config_is_refused(self):
        with self.assertRaises(size.SizeError) as ctx:
            size.size(rows(), cfg(fractional=True), prices=PRICES_MAP)
        self.assertIn("whole equity shares", str(ctx.exception))

    def test_prices_are_required(self):
        with self.assertRaises(size.SizeError) as ctx:
            size.size(rows(), cfg())
        self.assertIn("whole shares need a price", str(ctx.exception))

    def test_a_price_for_every_kept_ticker(self):
        prices = dict(PRICES_MAP)
        del prices["INFY"]
        with self.assertRaises(size.SizeError) as ctx:
            size.size(rows(), cfg(), prices=prices)
        self.assertIn("INFY", str(ctx.exception))

    def test_leftover_rupees_buy_one_more_share_at_a_time(self):
        prices = {"A": 333.0, "B": 1.0}
        r = size.size(size.parse_weights({"A": 50, "B": 50}),
                      cfg(budget=100000, cash_buffer_pct=0, max_position_pct=100,
                          min_order_inr=100), prices=prices)
        self.assertEqual(r["invested"] + r["idle"], 100000)
        self.assertLess(r["idle"], 2 * 333)


class Rules(unittest.TestCase):
    def prices(self):
        return {"A": 100.0, "B": 50.0, "C": 25.0, "D": 400.0}

    def test_cap_redistributes_until_nobody_is_over(self):
        w = size.parse_weights({"A": 60, "B": 30, "C": 10})
        r = size.size(w, cfg(budget=100000, cash_buffer_pct=0, max_position_pct=40,
                             min_order_inr=1), prices=self.prices())
        self.assertEqual(rupees(r), {"A": 40000, "B": 40000, "C": 20000})
        self.assertEqual(sorted(p["ticker"] for p in r["positions"] if p["capped"]),
                         ["A", "B"])

    def test_everything_capped_leaves_money_idle(self):
        w = size.parse_weights({"RELIANCE": 50, "TCS": 50})
        r = size.size(w, cfg(), prices=PRICES_MAP)
        self.assertEqual(rupees(r), {"RELIANCE": 125000, "TCS": 123000})
        self.assertEqual(r["idle"], 202000)
        self.assertIn("every stock is at its cap",
                      size.report(r, size.orders_from(r)).replace("\n", " "))

    def test_slices_under_the_minimum_are_dropped_and_shared_out(self):
        w = size.parse_weights({"A": 90, "B": 7, "C": 3})
        r = size.size(w, cfg(budget=10000, cash_buffer_pct=10,
                             max_position_pct=100, min_order_inr=500),
                      prices=self.prices())
        self.assertNotIn("C", rupees(r))
        self.assertEqual(r["dropped"][0]["ticker"], "C")
        self.assertIn("under your \u20b9500 minimum order", r["dropped"][0]["reason"])
        self.assertTrue(all(v >= 500 for v in rupees(r).values()))
        self.assertEqual(r["invested"] + r["idle"], 9000)

    def test_blocked_tickers_are_dropped_first(self):
        r = size.size(rows(), cfg(blocked=["tcs"]), prices=PRICES_MAP)
        self.assertNotIn("TCS", rupees(r))
        self.assertIn("blocked", r["dropped"][0]["reason"])

    def test_top_n(self):
        r = size.size(rows(), cfg(max_position_pct=100), prices=PRICES_MAP, top=2)
        self.assertEqual(sorted(rupees(r)), ["RELIANCE", "TCS"])

    def test_no_budget_is_an_error(self):
        with self.assertRaises(size.SizeError):
            size.size(rows(), {"cash_buffer_pct": 10}, prices=PRICES_MAP)

    def test_duplicate_tickers_are_an_error(self):
        with self.assertRaises(size.SizeError):
            size.size([{"ticker": "TCS", "name": "", "weight": 1},
                       {"ticker": "TCS", "name": "", "weight": 2}], cfg(),
                      prices=PRICES_MAP)


class Cli(unittest.TestCase):
    def test_write_orders_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "trader", "orders.json")
            code, text, _ = run(["--targets", TARGETS, "--config", CFG,
                                 "--prices", PRICES, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("left idle", text)
            self.assertIn("not financial advice", text)
            with open(out, encoding="utf-8") as fh:
                doc = json.load(fh)
            self.assertEqual(doc["status"], "proposed")
            self.assertIs(doc["paper"], True)
            self.assertEqual([o["symbol"] for o in doc["orders"]],
                             ["RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY"])
            self.assertTrue(all(o["product"] == "CNC" for o in doc["orders"]))

    def test_json_output_and_missing_targets(self):
        code, text, _ = run(["--targets", TARGETS, "--config", CFG, "--prices", PRICES,
                             "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["result"]["idle"], 100)
        code, _, err = run(["--targets", "/nonexistent/targets.json", "--config", CFG])
        self.assertEqual(code, 1)
        self.assertIn("no targets file", err)


if __name__ == "__main__":
    unittest.main()
