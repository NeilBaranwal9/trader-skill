import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

alerts = load("trader-alerts", "alerts")

QDIR = os.path.join(FIX, "trader-alerts")
DT = datetime.datetime

# The 2026 NSE trading holidays, as published in this pack's calendar.
NSE_2026 = ["2026-01-15", "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
            "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26",
            "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24",
            "2026-12-25"]


def ist(text):
    return alerts.parse_now(text)


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = alerts.main(argv)
    return code, out.getvalue(), err.getvalue()


class Calendar(unittest.TestCase):
    def test_holidays_match_the_published_list(self):
        self.assertEqual(sorted(alerts.NSE_HOLIDAYS), NSE_2026)
        for d in alerts.NSE_HOLIDAYS:
            self.assertLess(datetime.date.fromisoformat(d).weekday(), 5, d)

    def test_ist_is_a_fixed_offset(self):
        self.assertEqual(alerts.ist_offset(None), datetime.timedelta(hours=5, minutes=30))
        self.assertEqual(ist("2026-10-21T10:00"), DT(2026, 10, 21, 4, 30))
        self.assertEqual(ist("2026-12-01T09:15"), DT(2026, 12, 1, 3, 45))
        self.assertEqual(ist("2026-10-21T20:00:01Z"), DT(2026, 10, 21, 20, 0, 1))
        with self.assertRaises(alerts.AlertError):
            ist("tomorrow")

    def test_market_status(self):
        st = alerts.market_status(ist("2026-10-21T10:00"))
        self.assertTrue(st["open"])
        self.assertEqual(st["reason"], "regular session")
        self.assertTrue(alerts.market_status(ist("2026-10-21T09:15"))["open"])
        self.assertFalse(alerts.market_status(ist("2026-10-21T09:14"))["open"])
        self.assertEqual(alerts.market_status(ist("2026-10-21T09:05"))["reason"],
                         "pre-open call auction window (orders collect, no trades yet)")
        after = alerts.market_status(ist("2026-10-21T15:30"))
        self.assertFalse(after["open"])
        self.assertEqual(after["next_open"], "2026-10-22 09:15")
        dussehra = alerts.market_status(ist("2026-10-20T10:00"))
        self.assertFalse(dussehra["open"])
        self.assertIn("Dussehra", dussehra["reason"])
        self.assertEqual(dussehra["next_open"], "2026-10-21 09:15")
        self.assertEqual(alerts.market_status(ist("2026-10-17T10:00"))["reason"],
                         "weekend")
        self.assertFalse(alerts.market_status(ist("2028-03-01T10:00"))["calendar_known"])

    def test_session_hours(self):
        self.assertEqual((alerts.OPEN, alerts.CLOSE, alerts.PRE_OPEN),
                         (DT(2026, 10, 21, 9, 15).time(),
                          DT(2026, 10, 21, 15, 30).time(),
                          DT(2026, 10, 21, 9, 0).time()))


class Quotes(unittest.TestCase):
    def test_yahoo_fixture(self):
        with open(os.path.join(QDIR, "yahoo-RELIANCE.json"), encoding="utf-8") as fh:
            q = alerts.parse_yahoo(fh.read(), "RELIANCE")
        self.assertEqual(q["price"], 2500.00)
        self.assertEqual(q["prev_close"], 2487.10)
        self.assertEqual(q["currency"], "INR")
        self.assertEqual(q["time"], "2026-10-21T10:00:00Z")

    def test_nse_fixture_carries_the_circuit_band(self):
        with open(os.path.join(QDIR, "nse-RELIANCE.json"), encoding="utf-8") as fh:
            q = alerts.parse_nse_quote(json.load(fh), "RELIANCE")
        self.assertEqual(q["price"], 2500.00)
        self.assertEqual(q["prev_close"], 2487.10)
        self.assertEqual(q["circuit_upper"], 2625.00)
        self.assertEqual(q["circuit_lower"], 2375.00)
        self.assertEqual(q["source"], "nse")

    def test_yahoo_url_adds_the_exchange_suffix(self):
        self.assertEqual(alerts.to_yf_ticker("RELIANCE"), "RELIANCE.NS")
        self.assertEqual(alerts.to_yf_ticker("TCS.NS"), "TCS.NS")
        self.assertEqual(alerts.to_yf_ticker("TCS", "BSE"), "TCS.BO")
        self.assertIn("/chart/RELIANCE.NS?", alerts.yahoo_url("reliance"))
        self.assertIn("/chart/TCS.BO?", alerts.yahoo_url("TCS", "BSE"))

    def test_offline_quotes_and_errors(self):
        q, errors = alerts.get_quotes(["RELIANCE", "TCS", "ZZZZ"], "yahoo", QDIR)
        self.assertEqual(sorted(q), ["RELIANCE", "TCS"])
        self.assertEqual(q["TCS"]["price"], 4100.00)
        self.assertEqual(len(errors), 1)
        q, errors = alerts.get_quotes(["RELIANCE"], "nse", QDIR)
        self.assertEqual(q["RELIANCE"]["circuit_upper"], 2625.00)


class Rules(unittest.TestCase):
    def setUp(self):
        self.q, _ = alerts.get_quotes(["RELIANCE", "TCS", "HDFCBANK"], "yahoo", QDIR)
        self.open = alerts.market_status(ist("2026-10-21T10:00"))
        self.now = ist("2026-10-21T10:00")

    def test_a_target_rings_once(self):
        rules = [{"id": "reliance-2450", "symbol": "RELIANCE", "type": "above",
                  "price": 2450}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertEqual(len(rings), 1)
        self.assertIn("RELIANCE is \u20b92500", rings[0]["message"])
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(rings, [])

    def test_stop_and_rearm(self):
        rules = [{"id": "hdfc-stop", "symbol": "HDFCBANK", "type": "stop",
                  "price": 1800, "rearm": True}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertIn("your stop \u20b91800", rings[0]["message"])
        self.q["HDFCBANK"]["price"] = 1850.0
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(rings, [])
        self.assertNotIn("hdfc-stop", st["rung"])
        self.q["HDFCBANK"]["price"] = 1790.0
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(len(rings), 1)

    def test_pct_move_from_previous_close(self):
        small = [{"id": "tcs-1", "symbol": "TCS", "type": "pct_move", "pct": 1,
                  "direction": "down"}]
        self.assertEqual(alerts.evaluate(small, self.q, self.open, {}, self.now)[0], [])
        infy = {"INFY": {"price": 1600.0, "prev_close": 1612.50, "open": 1610.0}}
        move = [{"id": "infy-0.5", "symbol": "INFY", "type": "pct_move", "pct": 0.5}]
        rings, st = alerts.evaluate(move, infy, self.open, {}, self.now)
        self.assertIn("-0.78%", rings[0]["message"])

    def test_opening_bell_once_per_trading_day(self):
        rules = [{"id": "bell", "type": "opening_bell"}]
        closed = alerts.market_status(ist("2026-10-21T08:00"))
        self.assertEqual(alerts.evaluate(rules, {}, closed, {}, ist("2026-10-21T08:00"))[0], [])
        preopen = alerts.market_status(ist("2026-10-21T09:05"))
        self.assertEqual(alerts.evaluate(rules, {}, preopen, {}, ist("2026-10-21T09:05"))[0], [])
        rings, st = alerts.evaluate(rules, {}, self.open, {}, self.now)
        self.assertIn("Opening bell: the NSE regular session is open", rings[0]["message"])
        self.assertEqual(alerts.evaluate(rules, {}, self.open, st, ist("2026-10-21T11:00"))[0], [])
        nxt = alerts.market_status(ist("2026-10-22T09:15"))
        self.assertEqual(len(alerts.evaluate(rules, {}, nxt, st, ist("2026-10-22T09:15"))[0]), 1)

    def test_bad_rules(self):
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "moon"}], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "above", "symbol": "RELIANCE"}],
                            {}, self.open, {}, self.now)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.rules = os.path.join(self.d, "alerts.json")
        self.state = os.path.join(self.d, "state", "alerts.json")
        self.prices = os.path.join(self.d, "prices.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def check(self, now, source="yahoo"):
        return run(["check", "--rules", self.rules, "--state", self.state,
                    "--prices-out", self.prices, "--offline", QDIR, "--now", now,
                    "--source", source])

    def test_the_reel_portfolio_evening_and_morning(self):
        for args in (["--opening-bell"],
                     ["--symbol", "RELIANCE", "--above", "2600"],
                     ["--symbol", "HDFCBANK", "--stop", "1750"]):
            code, _, _ = run(["add", "--rules", self.rules] + args)
            self.assertEqual(code, 0)
        code, _, err = run(["add", "--rules", self.rules, "--symbol", "RELIANCE",
                            "--above", "2600"])
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

        code, text, _ = self.check("2026-10-21T15:35")
        self.assertEqual(code, 1)
        self.assertIn("Nothing hit", text)
        with open(self.prices, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["prices"], {"RELIANCE": 2500.00, "HDFCBANK": 1800.00})

        code, text, _ = self.check("2026-10-22T09:15")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Opening bell", text)
        self.assertIn("not an order", text)
        code, text, _ = self.check("2026-10-22T09:45")
        self.assertEqual(code, 1)

        code, text, _ = run(["list", "--rules", self.rules, "--state", self.state])
        self.assertIn("rang", text)
        self.assertEqual(run(["reset", "opening-bell", "--state", self.state])[0], 0)
        self.assertEqual(run(["reset", "opening-bell", "--state", self.state])[0], 1)

    def test_quote_write_merges_and_nse_circuits(self):
        code, text, _ = run(["quote", "RELIANCE", "TCS", "--offline", QDIR, "--write",
                             self.prices, "--now", "2026-10-21T10:00:00Z"])
        self.assertEqual(code, 0)
        self.assertIn("RELIANCE   \u20b92500", text)
        run(["quote", "INFY", "--offline", QDIR, "--write", self.prices])
        with open(self.prices, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(doc["prices"]), ["INFY", "RELIANCE", "TCS"])
        self.assertEqual(doc["detail"]["RELIANCE"]["prev_close"], 2487.10)

        run(["quote", "RELIANCE", "--source", "nse", "--offline", QDIR,
             "--write", self.prices])
        with open(self.prices, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["detail"]["RELIANCE"]["circuit_upper"], 2625.00)
        self.assertEqual(doc["detail"]["RELIANCE"]["circuit_lower"], 2375.00)

    def test_quote_holdings(self):
        pf = os.path.join(self.d, "portfolio.json")
        with open(pf, "w", encoding="utf-8") as fh:
            json.dump({"cash": 0, "positions": [{"ticker": "TCS", "shares": 1}]}, fh)
        code, text, _ = run(["quote", "--holdings", "--portfolio", pf, "--targets",
                             os.path.join(ROOT, "trader-budget", "targets.example.json"),
                             "--offline", QDIR, "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(json.loads(text)["quotes"]),
                         ["HDFCBANK", "ICICIBANK", "INFY", "RELIANCE", "TCS"])

    def test_clock_exit_codes(self):
        self.assertEqual(run(["clock", "--now", "2026-10-21T10:00"])[0], 0)
        code, text, _ = run(["clock", "--now", "2026-10-20T10:00"])
        self.assertEqual(code, 1)
        self.assertIn("Dussehra", text)
        code, text, _ = run(["clock", "--now", "2026-10-21T09:05"])
        self.assertEqual(code, 1)
        self.assertIn("pre-open", text)

    def test_check_without_rules(self):
        code, _, err = run(["check", "--rules", self.rules, "--offline", QDIR])
        self.assertEqual(code, 1)
        self.assertIn("no rules", err)

    def test_example_rules_file_uses_india(self):
        with open(os.path.join(ROOT, "trader-alerts", "alerts.example.json"),
                  encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual([r["id"] for r in doc["rules"]],
                         ["opening-bell", "reliance-above-2800", "tcs-stop-3800",
                          "infy-move-3", "hdfcbank-dip-1700"])


if __name__ == "__main__":
    unittest.main()
