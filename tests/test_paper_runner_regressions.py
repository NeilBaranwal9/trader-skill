"""Offline legacy-runner checks. Never start a loop or touch user journal paths."""
import datetime as dt
import importlib.util
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from _load import ROOT, load


def root_module(name):
    spec = importlib.util.spec_from_file_location("test_import_" + name, os.path.join(ROOT, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


crypto10 = root_module("run_crypto_10h")
crypto30 = root_module("run_crypto_30d")
nse = root_module("run_intraday_nse")
helpers = root_module("paper_runner_utils")
risk = load("trader-risk", "check")
NOW = dt.datetime(2026, 11, 12, 10, 8, tzinfo=risk.IST)


def candle(price=100, low=70, high=130):
    return {"timestamp": NOW - dt.timedelta(minutes=1), "open": 100,
            "high": high, "low": low, "close": price, "volume": 10}


def position():
    return {"quantity": 1, "entry_price": 100, "entry_time": NOW - dt.timedelta(seconds=30),
            "sl": 90, "tp": 120, "gross": 100, "fee": 0.1,
            "model": "M1_IDM_SWEEP", "confluence": "fixture", "order_id": "paper-1",
            "trend_at_entry": "up"}


class PaperObservationTests(unittest.TestCase):
    def test_historical_intrabar_ranges_cannot_trigger_a_new_positions_exit(self):
        self.assertIsNone(helpers.observed_exit(position(), candle()["close"]))

    def test_gap_stop_uses_observed_loss_and_target_does_not_award_extra_gain(self):
        self.assertEqual(helpers.observed_exit(position(), 80), (80, "SL_HIT"))
        self.assertEqual(helpers.observed_exit(position(), 140), (120, "TP_HIT"))

    def test_stale_price_does_not_produce_a_paper_fill(self):
        old = dict(candle(), timestamp=NOW - dt.timedelta(hours=1))
        with self.assertRaises(ValueError):
            helpers.observed_price([old], "5m", NOW)

    def test_loss_streak_counts_only_tail(self):
        trades = [{"pnl": -1}, {"pnl": -2}, {"pnl": 1}, {"pnl": -3}]
        self.assertEqual(helpers.consecutive_losses(trades), 1)

    def test_loss_pause_expires_without_retriggering_same_historical_losses(self):
        session = crypto30.SessionState()
        session.trade_log = [{"pnl": -1}] * 4
        self.assertIsNotNone(helpers.entry_pause_reason(session, risk, {}, NOW))
        self.assertIsNotNone(helpers.entry_pause_reason(session, risk, {}, NOW + dt.timedelta(minutes=20)))
        self.assertIsNone(helpers.entry_pause_reason(session, risk, {}, NOW + dt.timedelta(minutes=61)))

    def test_protective_exits_run_even_when_drawdown_blocks_entries(self):
        for module in (crypto10, crypto30, nse):
            with self.subTest(module=module.__name__), ExitStack() as stack:
                session = module.SessionState()
                session.cash = 1000
                session.positions = {"BTC-INR" if module != nse else "TCS": position()}
                symbol = next(iter(session.positions))
                stack.enter_context(patch.object(module, "_now", return_value=NOW))
                stack.enter_context(patch.object(module, "HAS_SMC", False))
                stack.enter_context(patch.object(module, "log_order"))
                stack.enter_context(patch.object(module, "_log_error" if module == crypto10 else "log_daemon"))
                fetch = "fetch_crypto_ohlcv" if module == crypto10 else "fetch_candles" if module == crypto30 else "fetch_nse_candles"
                stack.enter_context(patch.object(module, fetch, return_value=[candle(price=80)]))
                self.assertEqual(module.scan_and_trade(session, {symbol: 100}), 0)
                self.assertFalse(session.positions)
                self.assertEqual(session.trade_log[-1]["exit_price"], 80)

    def test_all_runners_ignore_pre_entry_wicks(self):
        for module in (crypto10, crypto30, nse):
            with self.subTest(module=module.__name__), ExitStack() as stack:
                session = module.SessionState()
                session.cash = 99900
                symbol = "BTC-INR" if module != nse else "TCS"
                session.positions = {symbol: position()}
                stack.enter_context(patch.object(module, "_now", return_value=NOW))
                stack.enter_context(patch.object(module, "HAS_SMC", False))
                stack.enter_context(patch.object(module, "log_order"))
                stack.enter_context(patch.object(module, "_log_error" if module == crypto10 else "log_daemon"))
                stack.enter_context(patch.object(module, "NSE_SYMBOLS" if module == nse else "SYMBOLS", []))
                fetch = "fetch_crypto_ohlcv" if module == crypto10 else "fetch_candles" if module == crypto30 else "fetch_nse_candles"
                stack.enter_context(patch.object(module, fetch, return_value=[candle()]))
                module.scan_and_trade(session, {symbol: 100})
                self.assertIn(symbol, session.positions)
                self.assertEqual(session.trade_log, [])

    def test_nse_cutoff_blocks_all_times_after_1445(self):
        for hour, minute in ((14, 45), (15, 0), (15, 20)):
            with self.subTest(hour=hour, minute=minute):
                with patch.object(nse, "_now", return_value=NOW.replace(hour=hour, minute=minute)), patch.object(nse, "fetch_nse_candles") as fetch:
                    self.assertEqual(nse.scan_and_trade(nse.SessionState(), {}), 0)
                    fetch.assert_not_called()

    def test_nse_holidays_and_close_are_respected(self):
        self.assertFalse(nse.is_market_hours(NOW.replace(month=11, day=24)))
        self.assertFalse(nse.is_market_hours(NOW.replace(hour=15, minute=30)))
        self.assertTrue(nse.is_market_hours(NOW))

    def test_nse_partial_bar_filter_uses_actual_interval(self):
        bar = dict(candle(), timestamp=NOW - dt.timedelta(minutes=3))
        with patch.object(nse, "_now", return_value=NOW):
            self.assertEqual(nse.get_closed_candles([bar], interval="15m"), [])

    def test_vda_losses_do_not_offset_positive_disposal_gains(self):
        self.assertEqual(helpers.positive_vda_gains([{"taxable_gain": 100}, {"pnl": -100}]), 100)


class PaperPersistenceTests(unittest.TestCase):
    def test_recovery_preserves_full_history_prices_cooldown_and_legacy_tds_accounting(self):
        for module in (crypto30, nse):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as temp:
                path = os.path.join(temp, "state.json")
                with patch.object(module, "SESSION_STATE", path), patch.object(module, "log_daemon"):
                    source = module.SessionState()
                    source.start_time = NOW
                    source.cash = 90000
                    source.trade_log = [{"pnl": 1, "close_date": "2026-11-12"}] * 250
                    source.cooldown.record_sell("TCS", True)
                    module.save_state(source, {"TCS": 4000})
                    recovered = module.SessionState()
                    self.assertTrue(module.load_state(recovered))
                    self.assertEqual(len(recovered.trade_log), 250)
                    self.assertEqual(recovered.current_prices["TCS"], 4000)
                    self.assertFalse(recovered.cooldown.is_cooled_down("TCS"))
                    if module == crypto30:
                        with open(path, encoding="utf-8") as fh:
                            saved = json.load(fh)
                        saved["tds_total"] = 100
                        saved.pop("tds_withheld")
                        with open(path, "w", encoding="utf-8") as fh:
                            json.dump(saved, fh)
                        legacy = module.SessionState()
                        module.load_state(legacy)
                        self.assertEqual(legacy.equity({}), 90000)

    def test_corrupt_saved_state_does_not_silently_restart_with_full_cash(self):
        for module in (crypto30, nse):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as temp:
                path = os.path.join(temp, "state.json")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("{}")
                with patch.object(module, "SESSION_STATE", path), patch.object(module, "log_daemon"), self.assertRaises(RuntimeError):
                    module.load_state(module.SessionState())

    def test_10h_new_outputs_are_isolated_without_overwriting_existing_files(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "new-experiment")
            names = ("ORDERS_LOG", "REPORT_LOG", "BALANCE_FILE", "_LEDGER_PATH", "SESSION_STATE")
            original = {name: getattr(crypto10, name) for name in names}
            try:
                self.assertEqual(crypto10.configure_output_dir(path), path)
                self.assertTrue(all(os.path.commonpath([path, getattr(crypto10, name)]) == path for name in names))
                with self.assertRaises(FileExistsError):
                    crypto10.configure_output_dir(path)
            finally:
                for name, value in original.items():
                    setattr(crypto10, name, value)


if __name__ == "__main__":
    unittest.main()
