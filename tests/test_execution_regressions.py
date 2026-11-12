"""Offline safety regressions for risk checks, broker tickets and fill accounting."""
import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load

risk = load("trader-risk", "check")
broker = load("trader-broker", "ticket")
TODAY = datetime.datetime.now(risk.IST).date().isoformat()
ORDER = {"symbol": "TCS", "exchange": "NSE", "side": "buy", "qty": 2,
         "type": "market", "product": "CNC", "time_in_force": "day"}
CONFIG = {"budget": 100000, "max_position_pct": 100, "cash_buffer_pct": 0,
          "min_order_inr": 0, "max_order_inr": 100000, "paper": True}


def checked(order=None, cfg=None, **kwargs):
    return risk.check([ORDER if order is None else order], CONFIG if cfg is None else cfg,
                      prices={"TCS": 4000, "INFY": 1500}, today=TODAY, **kwargs)


class RiskRegressions(unittest.TestCase):
    def test_nonfinite_and_bool_quantities_block_without_crashing(self):
        for value in (float("nan"), float("inf"), "-inf", True, False, 0, -1, "bad"):
            with self.subTest(value=value):
                self.assertEqual(checked(dict(ORDER, qty=value))["block"], 1)

    def test_invalid_limit_prices_are_not_replaced_by_quote(self):
        for value in (None, 0, -1, True, float("nan"), float("inf"), "bad"):
            with self.subTest(value=value):
                self.assertEqual(checked(dict(ORDER, type="limit", limit_price=value))["block"], 1)

    def test_limit_buy_uses_maximum_cash_commitment(self):
        cfg = dict(CONFIG, budget=9000)
        res = checked(dict(ORDER, type="limit", limit_price=5000), cfg)
        self.assertEqual(res["block"], 1)
        self.assertEqual(res["results"][0]["value_inr"], 10000)

    def test_zero_position_cap_is_respected(self):
        self.assertEqual(checked(cfg=dict(CONFIG, max_position_pct=0))["block"], 1)

    def test_limit_sale_marks_remaining_shares_at_market_before_next_cap(self):
        pf = {"cash": 0, "positions": [{"ticker": "TCS", "shares": 10}]}
        orders = [dict(ORDER, side="sell", qty=5, type="limit", limit_price=50),
                  dict(ORDER, symbol="INFY", qty=2)]
        res = risk.check(orders, dict(CONFIG, max_position_pct=25), portfolio=pf,
                         prices={"TCS": 100, "INFY": 100})
        self.assertEqual([r["verdict"] for r in res["results"]], ["PASS", "BLOCK"])
        self.assertIn("position", " ".join(res["results"][1]["reasons"]))

    def test_limit_buy_concentration_uses_market_value_and_post_fill_equity(self):
        order = dict(ORDER, qty=5, type="limit", limit_price=50)
        res = risk.check([order], dict(CONFIG, budget=1000, max_position_pct=30), prices={"TCS": 100})
        self.assertEqual(res["block"], 1)

    def test_malformed_config_fails_closed(self):
        for over in ({"cash_buffer_pct": -1}, {"max_position_pct": 101},
                     {"max_order_inr": float("nan")}, {"paper": "false"},
                     {"allow_short": "false"}, {"max_orders_per_day": 1.5}):
            with self.subTest(over=over), self.assertRaises(risk.RiskError):
                checked(cfg=dict(CONFIG, **over))

    def test_malformed_order_row_is_blocked(self):
        for row in ("TCS", 4, [], None):
            with self.subTest(row=row):
                res = risk.check([row], CONFIG, prices={"TCS": 4000})
                self.assertEqual(res["block"], 1)

    def test_missing_held_price_does_not_use_cost_basis_as_market_value(self):
        pf = {"cash": 5000, "positions": [{"ticker": "UNKNOWN", "shares": 2,
               "lots": [{"shares": 2, "cost": 1000000}]}]}
        with self.assertRaises(risk.RiskError):
            checked(portfolio=pf)

    def test_cnc_short_is_not_enabled_by_allow_short(self):
        self.assertEqual(checked(dict(ORDER, side="sell"), dict(CONFIG, allow_short=True))["block"], 1)

    def test_mis_short_cannot_pass_into_a_long_only_fill_ledger(self):
        order = dict(ORDER, side="sell", product="MIS")
        cfg = dict(CONFIG, allow_intraday=True, allow_short=True)
        self.assertEqual(checked(order, cfg)["block"], 1)

    def test_margin_flag_does_not_enable_unrecordable_borrowed_cash(self):
        cfg = dict(CONFIG, allow_margin=True)
        res = checked(cfg=cfg, portfolio={"cash": 1000, "positions": []})
        self.assertEqual(res["block"], 1)
        self.assertIn("ledger cannot represent", " ".join(res["results"][0]["reasons"]))

    def test_single_sided_circuit_is_enforced(self):
        res = checked(dict(ORDER, type="limit", limit_price=3000),
                      detail={"TCS": {"circuit_lower": 3500}})
        self.assertEqual(res["block"], 1)
        self.assertIn("circuit", " ".join(res["results"][0]["reasons"]))

    def test_risk_and_broker_bind_instrument_identity(self):
        for key, value in (("security_id", "123"), ("symboltoken", "456"),
                           ("broker_symbol", "OTHER-EQ"), ("notional", 1)):
            modified = dict(ORDER, **{key: value})
            self.assertEqual(risk.fingerprint(modified), broker.fingerprint(modified))
            self.assertNotEqual(risk.fingerprint(ORDER), risk.fingerprint(modified))

    def test_live_quote_uses_source_timestamp(self):
        current = datetime.datetime.now(risk.IST)
        stale = current - datetime.timedelta(hours=2)
        detail = {"TCS": {"time": stale.isoformat(), "fetched_at": current.isoformat()}}
        self.assertEqual(checked(cfg=dict(CONFIG, paper=False), detail=detail)["block"], 1)
        detail["TCS"]["time"] = current.isoformat()
        self.assertEqual(checked(cfg=dict(CONFIG, paper=False), detail=detail)["pass"], 1)

    def test_pending_order_fill_blocks_additional_orders(self):
        state = {"orders": [{"status": "placed", "symbol": "INFY", "side": "buy",
                              "date": TODAY, "fill_complete": False, "broker_order_id": "123"}]}
        self.assertEqual(checked(state=state)["block"], 1)

    def test_fill_updates_do_not_increment_order_count(self):
        rec = {"status": "placed", "date": TODAY, "broker_order_id": "123"}
        self.assertEqual(len(risk.placed_today({"orders": [rec, dict(rec, filled_qty=2)]}, TODAY)), 1)

    def test_crypto_invalid_levels_cannot_pass_on_absolute_distances(self):
        for levels in ((100, 99, 98), (100, 102, 104), (float("nan"), 1, 2)):
            self.assertFalse(risk.check_crypto_fee_gates(*levels)[0])
        self.assertFalse(risk.check_session_circuit_breaker(float("nan"), 0)[0])


class BrokerRegressions(unittest.TestCase):
    def test_conflicting_approval_amounts_and_side_are_rejected(self):
        order = dict(ORDER, type="limit", limit_price=3990)
        for reply in ("yes buy 2 at 5000", "yes 3990 shares", "yes sell 2 TCS",
                      "yes WIPRO", "yes 2 TCS and 5 more"):
            with self.subTest(reply=reply):
                self.assertFalse(broker.parse_yes(reply, order)[0])
        self.assertTrue(broker.parse_yes("yes buy 2 TCS at 3990", order)[0])

    def test_unknown_broker_and_invalid_payload_fail_closed(self):
        for order, name in ((ORDER, "typo"), (dict(ORDER, qty=True), "zerodha"),
                            (dict(ORDER, qty=float("nan")), "zerodha"),
                            (dict(ORDER, type="limit", limit_price=-1), "zerodha")):
            with self.subTest(order=order, broker=name), self.assertRaises(broker.TicketError):
                broker.tool_input(order, name)

    def test_instrument_ids_must_be_resolved_before_live_payload(self):
        for name in ("dhan", "angelone"):
            with self.subTest(broker=name), self.assertRaises(broker.TicketError):
                broker.tool_input(ORDER, name, require_complete=True)
        dhan = broker.tool_input(dict(ORDER, security_id="123", product="MIS"), "dhan",
                                 {"dhan_client_id": "456"}, require_complete=True)
        self.assertEqual(dhan["productType"], "INTRADAY")
        angel = broker.tool_input(dict(ORDER, symboltoken="123"), "angelone", require_complete=True)
        self.assertEqual(angel["producttype"], "DELIVERY")

    def test_paper_ticket_has_no_executable_tool(self):
        item = broker.ticket_json(ORDER, 1, CONFIG, checked(), {"orders": []}, TODAY)
        self.assertTrue(item["ready"])
        self.assertFalse(item["executable"])
        self.assertIsNone(item["tool"])

    def test_config_mode_change_invalidates_risk(self):
        ready, reason, _ = broker.status_of(ORDER, checked(), {"orders": []}, TODAY,
                                            dict(CONFIG, paper=False))
        self.assertFalse(ready)
        self.assertIn("config changed", reason)

    def test_duplicate_fingerprint_cannot_select_first_pass(self):
        report = risk.check([ORDER, ORDER], CONFIG, prices={"TCS": 4000}, today=TODAY)
        self.assertFalse(broker.status_of(ORDER, report, {"orders": []}, TODAY, CONFIG)[0])

    def test_batch_orders_need_prior_fills(self):
        second = dict(ORDER, symbol="INFY")
        report = risk.check([ORDER, second], CONFIG, prices={"TCS": 4000, "INFY": 1500}, today=TODAY)
        self.assertFalse(broker.status_of(second, report, {"orders": []}, TODAY, CONFIG)[0])
        state = {"orders": [{"fingerprint": broker.fingerprint(ORDER), "date": TODAY,
                             "status": "placed", "fill_complete": True}]}
        self.assertTrue(broker.status_of(second, report, state, TODAY, CONFIG)[0])

    def test_stale_live_check_is_not_executable(self):
        cfg = dict(CONFIG, paper=False)
        report = checked(cfg=cfg, detail={"TCS": {"time": datetime.datetime.now(risk.IST).isoformat()}})
        report["checked_at"] = (datetime.datetime.now(risk.IST) - datetime.timedelta(hours=1)).isoformat()
        self.assertFalse(broker.status_of(ORDER, report, {"orders": []}, TODAY, cfg)[0])

    def test_quotes_cannot_age_out_under_a_recent_risk_record(self):
        cfg = dict(CONFIG, paper=False)
        now = datetime.datetime.now(risk.IST)
        report = checked(cfg=cfg, detail={"TCS": {"time": now.isoformat()}})
        report["checked_at"] = now.isoformat()
        report["results"][0]["quotes_expire_at"] = (now - datetime.timedelta(seconds=1)).isoformat()
        self.assertFalse(broker.status_of(ORDER, report, {"orders": []}, TODAY, cfg)[0])


class FillRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "portfolio.json")

    def test_fill_import_is_idempotent(self):
        first = broker.apply_fill(self.path, CONFIG, "TCS", "buy", 2, 4000, TODAY, "exec-1")
        second = broker.apply_fill(self.path, CONFIG, "TCS", "buy", 2, 4000, TODAY, "exec-1")
        self.assertEqual(first, second)
        self.assertEqual(second["cash"], 92000)
        with self.assertRaises(broker.TicketError):
            broker.apply_fill(self.path, CONFIG, "TCS", "buy", 3, 4000, TODAY, "exec-1")

    def test_invalid_fill_does_not_create_portfolio(self):
        for qty, price in ((1, 0), (1, -10), (1, float("nan")), (True, 10), (float("inf"), 10)):
            with self.subTest(qty=qty, price=price), self.assertRaises(broker.TicketError):
                broker.apply_fill(self.path, CONFIG, "TCS", "buy", qty, price, TODAY, "bad")
        self.assertFalse(os.path.exists(self.path))

    def test_sell_requires_reconciled_tax_lots(self):
        pf = {"cash": 0, "positions": [{"ticker": "TCS", "shares": 5,
               "lots": [{"id": "old", "shares": 2, "cost": 7000, "date": TODAY}]}]}
        broker.write_json(self.path, pf)
        with self.assertRaises(broker.TicketError):
            broker.apply_fill(self.path, CONFIG, "TCS", "sell", 3, 4000, TODAY, "bad-sell")
        self.assertEqual(broker.read_json(self.path, "portfolio"), pf)

    def test_lot_ids_are_unique_after_fifo_removal(self):
        broker.apply_fill(self.path, CONFIG, "TCS", "buy", 1, 4000, TODAY, "a")
        broker.apply_fill(self.path, CONFIG, "TCS", "buy", 1, 4000, TODAY, "b")
        broker.apply_fill(self.path, CONFIG, "TCS", "sell", 1, 4000, TODAY, "c")
        pf = broker.apply_fill(self.path, CONFIG, "TCS", "buy", 1, 4000, TODAY, "d")
        ids = [lot["id"] for lot in pf["positions"][0]["lots"]]
        self.assertEqual(len(ids), len(set(ids)))


class ExecutionCliRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = os.path.join(self.tmp.name, "config.json")
        self.orders = os.path.join(self.tmp.name, "orders.json")
        self.prices = os.path.join(self.tmp.name, "prices.json")
        self.pf = os.path.join(self.tmp.name, "portfolio.json")
        self.state = os.path.join(self.tmp.name, "broker.json")
        self.verdicts = os.path.join(self.tmp.name, "risk.json")
        broker.write_json(self.cfg, dict(CONFIG, paper=False))
        broker.write_json(self.orders, {"orders": [ORDER]})
        stamp = datetime.datetime.now(risk.IST).isoformat()
        broker.write_json(self.prices, {"prices": {"TCS": 4000, "INFY": 1500},
                                        "detail": {"TCS": {"time": stamp}, "INFY": {"time": stamp}}})

    def risk_check(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return risk.main(["--orders", self.orders, "--config", self.cfg,
                              "--prices", self.prices, "--portfolio", self.pf,
                              "--state", self.state, "--out", self.verdicts])

    def call(self, command, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = broker.main([command, "--config", self.cfg, "--orders", self.orders,
                                "--state", self.state, "--risk", self.verdicts, *args])
        return code, out.getvalue(), err.getvalue()

    def fill(self, qty, execution_id):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return broker.main(["fill", "--symbol", "TCS", "--side", "buy", "--qty", str(qty),
                                "--price", "4000", "--fill-id", execution_id, "--broker-id", "order-1",
                                "--config", self.cfg, "--portfolio", self.pf, "--state", self.state])

    def test_live_cli_records_approval_without_implying_execution(self):
        self.assertEqual(self.risk_check(), 0)
        code, out, err = self.call("approve", "--index", "1", "--reply", "yes")
        self.assertEqual(code, 0, err)
        self.assertIn("Approved live payload", out)
        self.assertFalse(os.path.exists(self.pf))
        self.assertEqual(self.call("result", "--index", "1", "--status", "placed")[0], 1)
        self.assertEqual(self.call("result", "--index", "1", "--status", "placed", "--broker-id", "order-1")[0], 0)
        self.assertFalse(os.path.exists(self.pf))
        self.assertFalse(broker.load_state(self.state)["orders"][-1]["fill_complete"])

    def test_live_partial_fills_reconcile_once_and_limit_total(self):
        self.assertEqual(self.risk_check(), 0)
        self.assertEqual(self.call("approve", "--index", "1", "--reply", "yes")[0], 0)
        self.assertEqual(self.call("result", "--index", "1", "--status", "placed", "--broker-id", "order-1")[0], 0)
        self.assertEqual(self.fill(1, "exec-1"), 0)
        self.assertEqual(self.fill(1, "exec-1"), 0)
        self.assertEqual(broker.read_json(self.pf, "portfolio")["positions"][0]["shares"], 1)
        self.assertFalse(broker.load_state(self.state)["orders"][-1]["fill_complete"])
        self.assertEqual(self.fill(2, "exec-too-many"), 1)
        self.assertEqual(self.fill(1, "exec-2"), 0)
        self.assertTrue(broker.load_state(self.state)["orders"][-1]["fill_complete"])
        self.assertEqual(len(risk.placed_today(broker.load_state(self.state), TODAY)), 1)
        broker.write_json(self.orders, {"orders": [dict(ORDER, symbol="INFY")]})
        self.assertEqual(self.risk_check(), 0)

    def test_invalid_result_fill_preserves_approval_for_recovery(self):
        self.assertEqual(self.risk_check(), 0)
        self.assertEqual(self.call("approve", "--index", "1", "--reply", "yes")[0], 0)
        code, _, _ = self.call("result", "--index", "1", "--status", "placed", "--broker-id", "order-1",
                               "--filled-qty", "2", "--filled-price", "-1", "--portfolio", self.pf)
        self.assertEqual(code, 1)
        self.assertEqual(broker.load_state(self.state)["orders"][-1]["status"], "approved")
        self.assertFalse(os.path.exists(self.pf))

    def test_portfolio_changes_invalidate_snapshot(self):
        self.assertEqual(self.risk_check(), 0)
        broker.write_json(self.pf, {"cash": 1, "positions": []})
        code, _, err = self.call("approve", "--index", "1", "--reply", "yes")
        self.assertEqual(code, 1)
        self.assertIn("portfolio or prices changed", err)

    def test_paper_mode_cannot_record_a_live_placement(self):
        broker.write_json(self.cfg, CONFIG)
        self.assertEqual(self.risk_check(), 0)
        self.assertEqual(self.call("approve", "--index", "1", "--reply", "yes")[0], 0)
        code, _, err = self.call("result", "--index", "1", "--status", "placed", "--broker-id", "order-1")
        self.assertEqual(code, 1)
        self.assertIn("paper approval", err)


if __name__ == "__main__":
    unittest.main()
