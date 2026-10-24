import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

ticket = load("trader-broker", "ticket")
check = load("trader-risk", "check")

CFG_PATH = os.path.join(ROOT, "trader-budget", "config.example.json")
ORDERS_PATH = os.path.join(FIX, "trader-risk", "orders-reel.json")
TODAY = "2026-10-21"
RELIANCE = {"symbol": "RELIANCE", "exchange": "NSE", "side": "buy", "qty": "50",
            "product": "CNC", "type": "market", "time_in_force": "day"}
BATCH = ["RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY"]


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ticket.main(argv)
    return code, out.getvalue(), err.getvalue()


class ExplicitYes(unittest.TestCase):
    def yes(self, reply, order=RELIANCE):
        return ticket.parse_yes(reply, order, BATCH)[0]

    def test_plain_yes_counts(self):
        for r in ("yes", "Yes.", "YES", "y", "yes place it", "Yes, buy it",
                  "yes RELIANCE", "yes 50 RELIANCE", "yes 50 shares"):
            self.assertTrue(self.yes(r), r)

    def test_anything_else_does_not(self):
        for r in ("", "sure", "ok", "okay", "go", "do it", "yeah", "yep", "absolutely",
                  "send it", "yes to all", "yes, all of them", "yes to the rest",
                  "yes both", "yes TCS", "yes 29", "yes but make it 30", "yes?",
                  "no", "not yes", "yes, wait", "yes if it is under 2400"):
            self.assertFalse(self.yes(r), r)

    def test_amount_must_match_this_order(self):
        sell = {"symbol": "TCS", "exchange": "NSE", "side": "sell", "qty": "29",
                "product": "CNC", "type": "market", "time_in_force": "day"}
        self.assertTrue(self.yes("yes sell 29 TCS", sell))
        self.assertFalse(self.yes("yes sell 40", sell))


class TicketShape(unittest.TestCase):
    def test_zerodha_kite_payload(self):
        self.assertEqual(ticket.tool_input(RELIANCE, "zerodha"), {
            "exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY",
            "quantity": 50, "product": "CNC", "order_type": "MARKET", "validity": "DAY",
            "price": 0, "variety": "regular"})

    def test_limit_orders_carry_the_price(self):
        o = dict(RELIANCE, type="limit", limit_price="2495")
        p = ticket.tool_input(o, "zerodha")
        self.assertEqual((p["order_type"], p["price"]), ("LIMIT", 2495.0))

    def test_dhan_payload(self):
        p = ticket.tool_input(dict(RELIANCE), "dhan")
        self.assertEqual(p["exchangeSegment"], "NSE_EQ")
        self.assertEqual(p["transactionType"], "BUY")
        self.assertEqual(p["tradingSymbol"], "RELIANCE")
        self.assertEqual(p["productType"], "CNC")
        self.assertEqual(p["quantity"], 50)
        self.assertIn("securityId", p)

    def test_angelone_payload(self):
        p = ticket.tool_input(dict(RELIANCE), "angelone")
        self.assertEqual(p["tradingsymbol"], "RELIANCE-EQ")
        self.assertEqual(p["transactiontype"], "BUY")
        self.assertEqual(p["producttype"], "CNC")
        self.assertEqual(p["duration"], "DAY")
        self.assertEqual(p["quantity"], 50)
        self.assertIn("symboltoken", p)

    def test_fractional_qty_never_reaches_a_broker(self):
        with self.assertRaises(ticket.TicketError):
            ticket.tool_input(dict(RELIANCE, qty="2.5"), "zerodha")

    def test_plain_english(self):
        self.assertEqual(ticket.plain(RELIANCE),
                         "BUY 50 shares of RELIANCE on NSE, CNC (delivery), "
                         "market order, good for today")
        o = dict(RELIANCE, type="limit", limit_price="2495")
        self.assertEqual(ticket.plain(o),
                         "BUY 50 shares of RELIANCE on NSE, CNC (delivery), "
                         "limit order at \u20b92,495, good for today")


class DesktopConfig(unittest.TestCase):
    def test_example_is_kite_with_placeholder_keys(self):
        with open(os.path.join(ROOT, "trader-broker", "claude_desktop_config.example.json"),
                  encoding="utf-8") as fh:
            server = json.load(fh)["mcpServers"]["kite"]
        self.assertEqual((server["command"], server["args"]),
                         ("uvx", ["kite-mcp-server"]))
        for k in ("KITE_API_KEY", "KITE_API_SECRET"):
            self.assertIn("NEVER_IN_CHAT", server["env"][k])


class Flow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.orders = os.path.join(self.d, "orders.json")
        shutil.copy(ORDERS_PATH, self.orders)
        self.cfg = os.path.join(self.d, "config.json")
        shutil.copy(CFG_PATH, self.cfg)
        self.risk = os.path.join(self.d, "state", "risk.json")
        self.state = os.path.join(self.d, "state", "broker.json")
        self.pf = os.path.join(self.d, "portfolio.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def args(self, *extra):
        return list(extra) + ["--orders", self.orders, "--config", self.cfg,
                              "--risk", self.risk, "--state", self.state,
                              "--today", TODAY]

    def run_risk(self, today=TODAY):
        with redirect_stdout(io.StringIO()):
            return check.main(["--orders", self.orders, "--config", self.cfg,
                               "--portfolio", self.pf,
                               "--prices", os.path.join(FIX, "trader-alerts",
                                                        "prices-reel.json"),
                               "--state", self.state, "--today", today,
                               "--out", self.risk])

    def test_nothing_is_ready_before_the_risk_check(self):
        code, text, _ = run(self.args("show"))
        self.assertEqual(code, 1)
        self.assertIn("NOT READY", text)
        self.assertNotIn("Reply \"yes\"", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("not ready", err)

    def test_the_full_two_yes_flow(self):
        self.assertEqual(self.run_risk(), 0)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 0)
        self.assertIn("READY: trader-risk PASS", text)
        self.assertIn('"transaction_type": "BUY"', text)
        self.assertIn("Allow once", text)
        self.assertIn("PAPER account", text)

        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "sure"))
        self.assertEqual(code, 1)
        self.assertIn("Not recorded", text)
        self.assertFalse(os.path.exists(self.state))

        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 0)
        self.assertIn("place_order (kite-mcp-server)", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("APPROVED", err)

        code, text, _ = run(self.args("result", "--index", "1", "--status", "placed",
                                      "--broker-id", "2310abc",
                                      "--filled-qty", "50", "--filled-price", "2500",
                                      "--portfolio", self.pf))
        self.assertEqual(code, 0)
        with open(self.state, encoding="utf-8") as fh:
            st = json.load(fh)
        self.assertEqual([r["status"] for r in st["orders"]], ["approved", "placed"])
        self.assertEqual(st["orders"][0]["reply"], "yes")
        self.assertEqual(st["orders"][1]["broker_order_id"], "2310abc")
        with open(self.pf, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["cash"], 375000.0)
        self.assertEqual(doc["positions"][0]["ticker"], "RELIANCE")
        self.assertEqual(doc["positions"][0]["lots"][0]["cost"], 125000.0)
        self.assertEqual(doc["positions"][0]["lots"][0]["shares"], 50)

        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("DONE: placed", text)
        code, text, _ = run(["log", "--state", self.state, "--today", TODAY])
        self.assertIn("1 placed today", text)

        res = check.check([RELIANCE], {"budget": 500000, "max_position_pct": 100},
                          state=st, today=TODAY)
        self.assertIn("already placed today", res["results"][0]["reasons"][-1])

    def test_an_edited_order_is_not_ready(self):
        self.run_risk()
        with open(self.orders, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["orders"][0]["qty"] = "55"
        with open(self.orders, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 1)
        self.assertIn("was not in the last risk check", text)

    def test_yesterdays_check_does_not_count(self):
        self.run_risk(today="2026-10-20")
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("not today", text)

    def test_blocked_orders_are_never_ready(self):
        with open(self.cfg, encoding="utf-8") as fh:
            c = json.load(fh)
        c["blocked"] = ["RELIANCE"]
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump(c, fh)
        self.assertEqual(self.run_risk(), 1)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("BLOCKED by trader-risk", text)
        code, _, _ = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)

    def test_result_needs_an_approval_and_decline_is_logged(self):
        self.run_risk()
        code, _, err = run(self.args("result", "--index", "2", "--status", "placed"))
        self.assertEqual(code, 1)
        self.assertIn("no yes recorded", err)
        code, text, _ = run(self.args("decline", "--index", "2", "--reply", "no thanks"))
        self.assertEqual(code, 0)
        code, text, _ = run(self.args("show", "--index", "2"))
        self.assertIn("DONE: declined", text)

    def test_dhan_and_angelone_tickets_render_their_payload(self):
        self.run_risk()
        for broker in ("dhan", "angelone"):
            with open(self.cfg, encoding="utf-8") as fh:
                c = json.load(fh)
            c["broker"] = broker
            with open(self.cfg, "w", encoding="utf-8") as fh:
                json.dump(c, fh)
            code, text, _ = run(self.args("show", "--index", "1"))
            self.assertEqual(code, 0, broker)
            self.assertIn(broker, text.lower())
            self.assertIn("INSTRUMENT_MASTER", text.upper())

    def test_fill_sell_relieves_the_oldest_lot(self):
        pf = {"cash": 0, "positions": [{"ticker": "TCS", "shares": 3, "lots": [
            {"id": "TCS-1", "date": "2025-06-10", "shares": 2, "cost": 7000.0},
            {"id": "TCS-2", "date": "2026-04-15", "shares": 1, "cost": 4050.0}]}]}
        with open(self.pf, "w", encoding="utf-8") as fh:
            json.dump(pf, fh)
        code, text, _ = run(["fill", "--symbol", "TCS", "--side", "sell", "--qty", "2",
                             "--price", "4100", "--date", TODAY, "--portfolio", self.pf,
                             "--config", self.cfg])
        self.assertEqual(code, 0)
        with open(self.pf, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["cash"], 8200.0)
        lots = doc["positions"][0]["lots"]
        self.assertEqual([l["id"] for l in lots], ["TCS-2"])
        self.assertEqual(lots[0]["shares"], 1)
        code, _, err = run(["fill", "--symbol", "TCS", "--side", "sell", "--qty", "5",
                            "--price", "4100", "--portfolio", self.pf,
                            "--config", self.cfg])
        self.assertEqual(code, 1)
        code, _, err = run(["fill", "--symbol", "TCS", "--side", "sell", "--qty", "1.5",
                            "--price", "4100", "--portfolio", self.pf,
                            "--config", self.cfg])
        self.assertEqual(code, 1)
        self.assertIn("whole number", err)


if __name__ == "__main__":
    unittest.main()
