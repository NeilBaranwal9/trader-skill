import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")

CFG_PATH = os.path.join(ROOT, "trader-budget", "config.example.json")
ORDERS_PATH = os.path.join(FIX, "trader-risk", "orders-reel.json")
PRICES_PATH = os.path.join(FIX, "trader-alerts", "prices-reel.json")
TODAY = "2026-10-21"
PRICES = {"RELIANCE": 2500.00, "TCS": 4100.00, "HDFCBANK": 1800.00, "INFY": 1600.00,
          "ICICIBANK": 1100.00}
DETAIL = {"RELIANCE": {"circuit_upper": 2625.00, "circuit_lower": 2375.00},
          "TCS": {"circuit_upper": 4303.00, "circuit_lower": 3893.00}}


def cfg(**over):
    with open(CFG_PATH, encoding="utf-8") as fh:
        c = json.load(fh)
    c.update(over)
    return c


def reel_orders():
    with open(ORDERS_PATH, encoding="utf-8") as fh:
        return json.load(fh)["orders"]


def detail():
    with open(PRICES_PATH, encoding="utf-8") as fh:
        return json.load(fh)["detail"]


def buy(sym, qty):
    return {"symbol": sym, "exchange": "NSE", "side": "buy", "qty": str(qty),
            "product": "CNC", "type": "market", "time_in_force": "day"}


def verdicts(res):
    return [r["verdict"] for r in res["results"]]


def reasons(res, i):
    return " | ".join(res["results"][i]["reasons"])


class TheReel(unittest.TestCase):
    def test_the_five_buys_pass_on_a_fresh_5_lakh_paper_account(self):
        res = check.check(reel_orders(), cfg(), prices=PRICES, today=TODAY)
        self.assertEqual(verdicts(res), ["PASS"] * 5)
        self.assertEqual(res["cash_after"], 50100)
        self.assertIs(res["paper"], True)
        self.assertEqual(res["results"][0]["value_inr"], 125000)
        self.assertEqual(res["results"][0]["amount"], "50 shares")
        self.assertEqual(res["results"][0]["product"], "CNC")

    def test_a_sixth_buy_is_blocked_three_ways(self):
        res = check.check(reel_orders() + [buy("RELIANCE", 10)], cfg(), prices=PRICES,
                          today=TODAY)
        self.assertEqual(verdicts(res), ["PASS"] * 5 + ["BLOCK"])
        why = reasons(res, 5)
        self.assertIn("cash:", why)
        self.assertIn("position:", why)
        self.assertIn("duplicate:", why)

    def test_fingerprint_is_shared_with_the_broker(self):
        o = reel_orders()[0]
        self.assertEqual(check.fingerprint(o), ticket.fingerprint(o))
        self.assertEqual(check.fingerprint(dict(o, why="anything")), check.fingerprint(o))
        self.assertNotEqual(check.fingerprint(dict(o, qty="51")), check.fingerprint(o))


class IndianRules(unittest.TestCase):
    def one(self, order, **over):
        res = check.check([order], cfg(**over), prices=PRICES, detail=DETAIL,
                          today=TODAY)
        return res["results"][0]

    def test_fractional_quantities_are_blocked(self):
        r = self.one(dict(buy("TCS", "2.5")))
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("fractional", " ".join(r["reasons"]))

    def test_notional_orders_are_blocked(self):
        r = self.one({"symbol": "HDFCBANK", "exchange": "NSE", "side": "buy",
                      "notional": "50000", "type": "market", "time_in_force": "day"})
        self.assertIn("whole equity shares only", " ".join(r["reasons"]))

    def test_mis_needs_allow_intraday_and_nrml_requires_an_actual_derivatives_route(self):
        mis = dict(buy("TCS", 2), product="MIS")
        self.assertIn("MIS is intraday leverage", " ".join(self.one(mis)["reasons"]))
        self.assertEqual(self.one(mis, allow_intraday=True)["verdict"], "PASS")
        nrml = dict(buy("TCS", 2), product="NRML")
        self.assertIn("NRML is a derivatives product", " ".join(self.one(nrml)["reasons"]))
        self.assertEqual(self.one(nrml, allow_fno=True)["verdict"], "BLOCK")
        self.assertIn("unknown product", " ".join(self.one(dict(buy("TCS", 2),
                                                                product="XYZ"))["reasons"]))

    def test_limit_orders_outside_the_circuit_are_blocked(self):
        over = dict(buy("RELIANCE", 1), type="limit", limit_price="2700")
        self.assertIn("circuit", " ".join(self.one(over)["reasons"]))
        inside = dict(buy("RELIANCE", 1), type="limit", limit_price="2600")
        self.assertEqual(self.one(inside)["verdict"], "PASS")
        no_band = dict(buy("INFY", 1), type="limit", limit_price="2000")
        self.assertEqual(self.one(no_band)["verdict"], "PASS")

    def test_limit_orders_need_a_price_and_types_are_limited(self):
        nolimit = {"symbol": "TCS", "exchange": "NSE", "side": "buy", "qty": "2",
                   "product": "CNC", "type": "limit", "time_in_force": "day"}
        self.assertIn("needs a limit_price", " ".join(self.one(nolimit)["reasons"]))
        bad_type = dict(buy("TCS", 2), type="stop")
        self.assertIn("market or limit", " ".join(self.one(bad_type)["reasons"]))

    def test_exchange_must_be_nse_or_bse(self):
        r = self.one(dict(buy("TCS", 2), exchange="LSE"))
        self.assertIn("exchange must be NSE or BSE", " ".join(r["reasons"]))

    def test_only_nse_bse_symbols(self):
        crypto = {"symbol": "BTC/USD", "exchange": "NSE", "side": "buy", "qty": "1",
                  "product": "CNC", "type": "market", "time_in_force": "day"}
        self.assertIn("not look like an NSE/BSE equity symbol",
                      " ".join(self.one(crypto)["reasons"]))
        eq = self.one(dict(buy("RELIANCE-EQ", 2)))
        self.assertEqual(eq["verdict"], "PASS")
        self.assertEqual(eq["symbol"], "RELIANCE")

    def test_max_and_min_order_in_inr(self):
        prices = dict(PRICES, SUZLON=60.0)
        res = check.check([buy("TCS", 100)], cfg(max_position_pct=100), prices=prices,
                          today=TODAY)
        self.assertIn("over your \u20b92,00,000 max order",
                      " ".join(res["results"][0]["reasons"]))
        res = check.check([buy("SUZLON", 5)], cfg(), prices=prices, today=TODAY)
        self.assertIn("under your \u20b9500 minimum",
                      " ".join(res["results"][0]["reasons"]))

    def test_blocked_list(self):
        r = self.one(buy("TCS", 2), blocked=["TCS"])
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("blocked list", r["reasons"][0])

    def test_share_orders_need_a_price(self):
        r = self.one({"symbol": "ZZZZ", "exchange": "NSE", "side": "buy", "qty": "2",
                      "product": "CNC", "type": "market", "time_in_force": "day"})
        self.assertIn("no price for ZZZZ", " ".join(r["reasons"]))


class Account(unittest.TestCase):
    PF = {"cash": 50000.0, "positions": [
        {"ticker": "ICICIBANK", "shares": 50,
         "lots": [{"date": "2026-01-05", "shares": 30, "cost": 30000.0},
                  {"date": "2026-07-10", "shares": 20, "cost": 23000.0}]}]}

    def test_short_sales_are_blocked(self):
        sell = {"symbol": "ICICIBANK", "exchange": "NSE", "side": "sell", "qty": "60",
                "product": "CNC", "type": "market", "time_in_force": "day"}
        r = check.check([sell], cfg(), portfolio=self.PF, prices=PRICES, today=TODAY)["results"][0]
        self.assertIn("short:", " ".join(r["reasons"]))
        sell["qty"] = "40"
        r = check.check([sell], cfg(), portfolio=self.PF, prices=PRICES, today=TODAY)["results"][0]
        self.assertEqual(r["verdict"], "PASS")

    def test_a_sell_frees_cash_for_a_later_buy(self):
        orders = [{"symbol": "ICICIBANK", "exchange": "NSE", "side": "sell",
                   "qty": "50", "product": "CNC", "type": "market",
                   "time_in_force": "day"},
                  buy("HDFCBANK", 30)]
        res = check.check(orders, cfg(max_position_pct=100), portfolio=self.PF,
                          prices=PRICES, today=TODAY)
        self.assertEqual(verdicts(res), ["PASS", "PASS"])

    def test_margin(self):
        r = check.check([buy("TCS", 100)], cfg(cash_buffer_pct=0, max_position_pct=100),
                        portfolio={"cash": 40000, "positions": []}, prices=PRICES,
                        today=TODAY)["results"][0]
        self.assertIn("margin", " ".join(r["reasons"]))

    def test_daily_limit_and_already_placed_today(self):
        placed = {"orders": [{"symbol": "T%d" % i, "side": "buy", "status": "placed",
                              "at": TODAY + "T10:00:00"} for i in range(10)]}
        res = check.check([buy("TCS", 1)], cfg(), prices=PRICES, state=placed,
                          today=TODAY)
        self.assertIn("daily limit", reasons(res, 0))
        res = check.check([buy("TCS", 1)], cfg(), prices=PRICES, state=placed,
                          today="2026-10-22")
        self.assertEqual(verdicts(res), ["PASS"])
        ko = {"orders": [{"symbol": "TCS", "side": "buy", "status": "placed",
                          "at": TODAY + "T10:00:00"}]}
        res = check.check([buy("TCS", 1)], cfg(), state=ko, today=TODAY)
        self.assertIn("already placed today", reasons(res, 0))

    def test_live_account_warns(self):
        res = check.check([buy("TCS", 1)], cfg(paper=False), prices=PRICES, today=TODAY)
        self.assertIn("LIVE", res["warnings"][0])


class Cli(unittest.TestCase):
    def test_writes_verdicts_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "state", "risk.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = check.main(["--orders", ORDERS_PATH, "--config", CFG_PATH,
                                   "--portfolio", os.path.join(d, "none"),
                                   "--prices", PRICES_PATH,
                                   "--state", os.path.join(d, "none"),
                                   "--today", TODAY, "--out", out])
            self.assertEqual(code, 0)
            self.assertIn("5 passed, 0 blocked", buf.getvalue())
            self.assertIn("not financial advice", buf.getvalue())
            with open(out, encoding="utf-8") as fh:
                rec = json.load(fh)
            self.assertEqual(rec["date"], TODAY)
            self.assertEqual(len(rec["results"]), 5)
            self.assertTrue(all(len(r["fingerprint"]) == 16 for r in rec["results"]))

            bad = os.path.join(d, "orders.json")
            with open(bad, "w", encoding="utf-8") as fh:
                json.dump({"orders": reel_orders() + [buy("RELIANCE", 10)]}, fh)
            with redirect_stdout(io.StringIO()):
                code = check.main(["--orders", bad, "--config", CFG_PATH,
                                   "--portfolio", os.path.join(d, "none"),
                                   "--prices", PRICES_PATH,
                                   "--state", os.path.join(d, "none"),
                                   "--today", TODAY, "--no-write"])
            self.assertEqual(code, 1)

    def test_missing_orders_file(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(check.main(["--orders", "/nonexistent.json", "--no-write"]), 1)
        self.assertIn("no orders file", err.getvalue())


if __name__ == "__main__":
    unittest.main()
