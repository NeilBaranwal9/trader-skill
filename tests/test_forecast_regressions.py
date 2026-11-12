"""Offline regressions for causal analysis, forecast units and shadow execution."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import numpy as np
import pandas as pd
from _load import load

smc = load("trader-smc", "smc_engine")
ke = load("trader-kronos", "kronos_extended")
orch = load("trader-orchestrator", "live_self_tester")
brain = load("trader-brain", "brain_cli")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def candle(i=0, o=100, h=102, l=98, c=100):
    return {"timestamp": dt.datetime(2026, 10, 21, 10, tzinfo=IST) + dt.timedelta(minutes=5*i),
            "open": o, "high": h, "low": l, "close": c, "volume": 10, "is_closed": True}


def eligible_state():
    return {"structure": {"trend": "up", "idm_active": None, "idm_swept": True},
            "three_bs": {"all_three": True}, "entry_models": [{"model": "M2_FIRST_OB"}],
            "dealing_range": {"low": 95, "high": 115, "equilibrium": 105,
                              "zone": "discount", "ote": {0.705: 100}}}


class CausalSMC(unittest.TestCase):
    def test_related_paper_history_does_not_validate_ote_decision(self):
        without = brain.decide(eligible_state())
        with_history = brain.decide(eligible_state(), self_test={"available": True, "closed": 100, "win_rate": 1.0})
        self.assertEqual(without, with_history)

    def test_appending_data_does_not_rewrite_structure(self):
        prices = [100, 102, 106, 103, 101, 104, 108, 110, 105, 103, 100, 98, 103, 105, 109, 95]
        bars = [candle(i, p, p+1, p-1, p) for i, p in enumerate(prices)]
        full = smc.map_structure(bars)["events"]
        for n in range(2, len(bars)):
            self.assertEqual(smc.map_structure(bars[:n])["events"], [e for e in full if e["index"] < n])

    def test_no_pdh_from_previous_intraday_candle(self):
        data = smc.map_liquidity([candle(i) for i in range(10)])
        self.assertFalse(any(x["type"] in ("PDH", "PDL") for x in data["external"]))

    def test_opening_range_is_latest_day_only(self):
        bars = [candle(i, 100, 101, 99, 100) for i in range(4)]
        for i, bar in enumerate(bars):
            bar["timestamp"] = dt.datetime(2026, 10, 21 if i < 2 else 22, 9, 15 + 5*(i%2), tzinfo=IST)
        bars[0].update(open=500, high=501, low=499, close=500)
        self.assertEqual(smc.compute_opening_range_cbdr(bars)["high"], 101)

    def test_ob_distal_edges_correct(self):
        bar = candle(o=101, h=103, l=97, c=99)
        bullish = smc._build_ob([bar], 0, "bullish", None)
        bearish = smc._build_ob([bar], 0, "bearish", None)
        self.assertLess(bullish["distal"], bullish["proximal"])
        self.assertGreater(bearish["distal"], bearish["proximal"])

    def test_extreme_model_requires_a_touch(self):
        state = eligible_state()
        block = {"direction": "bullish", "proximal": 90, "distal": 88, "is_extreme": True}
        models = smc.detect_entry_models([candle(i) for i in range(10)], state["structure"], [], [block], {}, {})
        self.assertFalse(any(m["model"] == "M4_EXTREME_OB" for m in models))

    def test_invalid_ohlc_rejected(self):
        bars = [candle(i) for i in range(10)]
        bars[3]["close"] = float("nan")
        with self.assertRaises(smc.SMCEngineError):
            smc.analyze(bars)

    def test_nine_closed_plus_live_does_not_pass_minimum(self):
        bars = [candle(i) for i in range(10)]
        bars[-1]["is_closed"] = False
        with self.assertRaises(smc.SMCEngineError):
            smc.analyze(bars, market="crypto")

    def test_sell_ote_is_in_premium(self):
        dr = smc.compute_dealing_range([candle()])
        self.assertGreater(dr["ote_sell"][0.705], dr["equilibrium"])
        self.assertLess(dr["ote"][0.705], dr["equilibrium"])


class ProbabilitySemantics(unittest.TestCase):
    def probabilities(self, path):
        return ke.compute_trading_probabilities(np.array([path], dtype=float), np.zeros(6), np.ones(6), 100, 105, 110, 95)

    def test_wick_stop_is_a_loss_despite_close_recovery(self):
        p = self.probabilities([[100, 102, 94, 101, 0, 0], [101, 111, 99, 110, 0, 0]])
        self.assertEqual(p["sl_prob"], 1)
        self.assertEqual(p["win_prob_tp1"], 0)
        self.assertEqual(p["stop_hunt_prob"], 1)

    def test_same_bar_stop_target_collision_is_conservative(self):
        p = self.probabilities([[100, 111, 94, 106, 0, 0]])
        self.assertEqual(p["win_prob_tp1"], 0)
        self.assertEqual(p["ambiguous_bar_fraction"], 1)

    def test_limit_that_never_fills_is_not_a_win(self):
        paths = np.array([[[105, 110, 104, 109, 1, 1], [109, 115, 108, 114, 1, 1]]], dtype=float)
        result = ke.compute_trading_probabilities(paths, np.zeros(6), np.ones(6), 100, 110, 115, 95, entry_mode="limit")
        self.assertEqual(result["filled_samples"], 0)
        self.assertEqual(result["fill_probability"], 0)
        self.assertEqual(result["win_prob_tp1"], 0)

    def test_wick_limit_fill_does_not_count_earlier_target(self):
        paths = np.array([[[106, 111, 99, 103, 1, 1]]], dtype=float)
        result = ke.compute_trading_probabilities(paths, np.zeros(6), np.ones(6), 100, 105, 110, 95, entry_mode="limit")
        self.assertEqual(result["filled_samples"], 1)
        self.assertEqual(result["win_prob_tp1"], 0)

    def test_conditional_and_unconditional_wins_are_separate(self):
        paths = np.array([[[100, 104, 99, 103, 1, 1], [103, 111, 102, 110, 1, 1]],
                          [[105, 110, 104, 109, 1, 1], [109, 115, 108, 114, 1, 1]]], dtype=float)
        result = ke.compute_trading_probabilities(paths, np.zeros(6), np.ones(6), 100, 105, 110, 95, entry_mode="limit")
        self.assertEqual(result["fill_probability"], 0.5)
        self.assertEqual(result["win_prob_tp1"], 1)
        self.assertEqual(result["unconditional_win_prob_tp1"], 0.5)

    def test_empty_paths_rejected(self):
        with self.assertRaises(ke.KronosExtendedError):
            ke.compute_trading_probabilities(np.empty((0, 3, 6)), np.zeros(6), np.ones(6), 100, 105, 110, 95)

    def test_wrong_side_target_rejected(self):
        with self.assertRaises(ke.KronosExtendedError):
            ke.compute_trading_probabilities(np.ones((1, 1, 6)), np.zeros(6), np.ones(6), 100, 99, 110, 95)

    def test_last_nse_bar_rolls_to_next_open_preserving_timezone(self):
        last = dt.datetime(2026, 10, 21, 15, 25, tzinfo=IST)
        result = ke.next_trading_time(last, 5)
        self.assertEqual(result, dt.datetime(2026, 10, 22, 9, 15, tzinfo=IST))
        self.assertIsNotNone(result.tzinfo)

    def test_unknown_calendar_year_rejected(self):
        with self.assertRaises(ke.KronosExtendedError):
            ke.next_trading_time(dt.datetime(2026, 12, 31, 15, 25), 5)

    def test_invalid_interval_rejected(self):
        with self.assertRaises(ke.KronosExtendedError):
            ke.next_trading_time(dt.datetime(2026, 10, 21, 10), 0)


@unittest.skipUnless(ke.HAS_TORCH, "torch optional")
class InferenceMechanics(unittest.TestCase):
    def test_irregular_final_window_has_no_duplicate_tokens(self):
        class IdentityTokenizer:
            def encode(self, x, half=True):
                return x[:, :, 0], x[:, :, 0]
        data = np.repeat(np.arange(769, dtype=np.float32)[:, None], 6, axis=1)
        s1, _, mean, std = ke.rolling_window_encode(IdentityTokenizer(), data)
        self.assertEqual(s1.shape[1], 769)
        np.testing.assert_allclose(s1.numpy()[0], (data[:, 0] - mean[0])/std[0])

    def test_rolling_context_stamps_match_tokens(self):
        import torch
        class Model:
            def eval(self): return self
            def decode_s1(self, a, b, stamp):
                if a.shape[1] != stamp.shape[1]:
                    raise AssertionError("timestamp mismatch")
                return torch.zeros(a.shape[0], a.shape[1], 4), torch.zeros(a.shape[0], 1, 2)
            def decode_s2(self, context, token):
                return torch.zeros(token.shape[0], 1, 4)
        class Tokenizer:
            def decode(self, ids, half=True):
                return torch.zeros(ids[0].shape[0], ids[0].shape[1], 6)
        out = ke.monte_carlo_trajectories(Model(), Tokenizer(), torch.zeros(1, 5, dtype=torch.long),
            torch.zeros(1, 5, dtype=torch.long), torch.zeros(1, 5, 5), torch.zeros(1, 3, 5),
            pred_len=3, num_samples=2, max_context=3)
        self.assertEqual(out.shape, (2, 3, 6))

    def test_forecast_returns_price_units_and_actual_history(self):
        import torch
        predictor = ke.KronosExtendedPredictor.__new__(ke.KronosExtendedPredictor)
        predictor.max_context, predictor.device = 512, "cpu"
        predictor.scaled_base, predictor.attn_temp = 10000, 1
        predictor.model, predictor.tokenizer = object(), object()
        bars = [candle(0), candle(1)]
        bars[1]["timestamp"] = dt.datetime(2026, 10, 26, 10, tzinfo=IST)
        captured = {}
        def sample(*args, **kwargs):
            captured["stamps"] = args[4].numpy()
            return np.zeros((2, 2, 6))
        encoded = (torch.zeros(1, 2, dtype=torch.long), torch.zeros(1, 2, dtype=torch.long), np.array([100, 102, 98, 100, 10, 1000]), np.ones(6))
        with patch.object(ke, "rolling_window_encode", return_value=encoded), patch.object(ke, "monte_carlo_trajectories", side_effect=sample):
            result = predictor.forecast(pd.DataFrame(bars), bars[-1]["timestamp"], pred_len=2, num_samples=2)
        self.assertEqual(result["mean_trajectory"][0, 3], 100)
        self.assertEqual(captured["stamps"][0, 0, 3], 21)
        self.assertEqual(captured["stamps"][0, 1, 3], 26)

    def test_cache_compares_to_observed_close_and_includes_parameters(self):
        predictor = ke.KronosExtendedPredictor.__new__(ke.KronosExtendedPredictor)
        predictor.max_context, predictor.model = 512, object()
        predictor._forecast_cache = {}
        trajectory = np.array([[[90, 95, 85, 90, 1, 1], [95, 99, 94, 98, 1, 1]]], dtype=float)
        predictor.forecast = Mock(return_value={"trajectories": trajectory, "mean_trajectory": trajectory[0], "timestamps": []})
        frame = pd.DataFrame([candle(0), candle(1)])
        summary = predictor.forecast_cached(frame, frame.iloc[-1]["timestamp"], num_samples=1, pred_len=2)
        self.assertEqual(summary["prob_up"], 0)
        self.assertAlmostEqual(summary["expected_return_pct"], -2)
        predictor.forecast_cached(frame, frame.iloc[-1]["timestamp"], num_samples=1, pred_len=2)
        self.assertEqual(predictor.forecast.call_count, 1)
        predictor.forecast_cached(frame, frame.iloc[-1]["timestamp"], num_samples=2, pred_len=2)
        self.assertEqual(predictor.forecast.call_count, 2)


class ShadowExecution(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = str(Path(self.temp.name)/"ledger.json")
        self.patches = [patch.object(orch, "LEDGER_PATH", self.ledger), patch.object(orch, "CALIBRATION_PATH", str(Path(self.temp.name)/"calibration.json"))]
        for p in self.patches: p.start()
    def tearDown(self):
        for p in self.patches: p.stop()
        self.temp.cleanup()
    def trade(self, symbol="A", status="open"):
        return {"id": symbol, "symbol": symbol, "model": "M2_FIRST_OB", "status": status,
                "entry_time": candle()["timestamp"].isoformat(), "entry_price": 100, "limit_price": 100,
                "direction": "buy", "sl": 95, "tp1": 105, "tp2": 110, "friction_inr": 0,
                "mfe": 0, "mae": 0, "simulation_version": 2}
    def save(self, trades):
        orch.save_json(self.ledger, {"trades": trades})
    def test_reset_respects_active_writer_lock(self):
        self.save([self.trade()])
        Path(self.ledger + ".lock").write_text("active writer")
        with self.assertRaises(orch.SelfTesterError):
            orch.main(["reset"])
        self.assertEqual(len(json.loads(Path(self.ledger).read_text())["trades"]), 1)
        self.assertTrue(Path(self.ledger + ".lock").exists())

    def test_invalid_symbol_data_does_not_abort_other_symbols(self):
        self.save([self.trade("A"), self.trade("B")])
        invalid = candle(1)
        invalid["close"] = float("nan")
        feeds = {"A": [invalid], "B": [candle(1, 100, 106, 99, 105)]}
        with patch.object(orch, "fetch_live_candles", side_effect=lambda symbol: feeds[symbol]), patch.object(orch, "is_market_hours", return_value=False):
            result = orch.run_once(["A", "B"], use_kronos=False)
        self.assertIn("grading failed", result["symbols"]["A"]["error"])
        self.assertEqual(result["symbols"]["B"]["candles"], 1)
        trades = json.loads(Path(self.ledger).read_text())["trades"]
        self.assertEqual(trades[0]["status"], "open")
        self.assertEqual(trades[1]["status"], "tp1_hit")

    def test_other_symbols_are_never_graded(self):
        self.save([self.trade("A"), self.trade("B")])
        result = orch.grade_open_trades([candle(1, 100, 106, 99, 105)], "A")
        self.assertEqual([t["status"] for t in result["trades"]], ["tp1_hit", "open"])
    def test_symbol_required_for_ambiguous_ledger(self):
        self.save([self.trade("A"), self.trade("B")])
        with self.assertRaises(orch.SelfTesterError): orch.grade_open_trades([candle(1)])
    def test_tp1_exit_is_not_rewritten_by_later_stop(self):
        self.save([self.trade()])
        result = orch.grade_open_trades([candle(1, 100, 106, 99, 105), candle(2, 105, 106, 94, 95)], "A")
        self.assertEqual(result["trades"][0]["status"], "tp1_hit")
        self.assertEqual(result["trades"][0]["exit_price"], 105)
    def test_unfilled_limit_is_not_a_winning_trade(self):
        self.save([self.trade(status="pending")])
        result = orch.grade_open_trades([candle(1, 106, 112, 105, 110)], "A")
        self.assertEqual(result["trades"][0]["status"], "pending")
        self.assertNotIn("pnl", result["trades"][0])
    def test_wick_fill_does_not_claim_earlier_target(self):
        self.save([self.trade(status="pending")])
        result = orch.grade_open_trades([candle(1, 106, 110, 99, 103)], "A")
        self.assertEqual(result["trades"][0]["status"], "open")
    def test_gap_through_stop_uses_open_price(self):
        self.save([self.trade()])
        result = orch.grade_open_trades([candle(1, 90, 92, 89, 91)], "A")
        self.assertEqual(result["trades"][0]["exit_price"], 90)
    def test_duplicate_detection_is_idempotent(self):
        bars = [candle(i) for i in range(10)]
        self.save([])
        with patch.object(orch.smc, "analyze", return_value=eligible_state()):
            self.assertIsNotNone(orch.detect_and_log_shadow_trade("A", bars))
            self.assertIsNone(orch.detect_and_log_shadow_trade("A", bars))
        self.assertEqual(len(json.loads(Path(self.ledger).read_text())["trades"]), 1)
    def test_repeated_poll_does_not_advance_pending_expiry(self):
        self.save([self.trade(status="pending")])
        bars = [candle(1, 106, 112, 105, 110)]
        orch.grade_open_trades(bars, "A")
        result = orch.grade_open_trades(bars, "A")
        self.assertEqual(result["trades"][0]["pending_bars"], 1)


class BrainCoverage(unittest.TestCase):
    def test_missing_structure_is_avoid(self):
        self.assertEqual(brain.decide(None)["recommendation"], "AVOID")
    def test_missing_btc_regime_is_explicit(self):
        with patch("trader_india_utils.fetch_crypto_ohlcv", side_effect=OSError("offline")):
            regime = brain.check_btc_macro_regime()
        self.assertFalse(regime["available"])
        self.assertIsNone(regime["bearish"])

    def test_crypto_missing_forecast_cannot_buy(self):
        regime = {"bearish": False, "btc_1h_trend": "up", "btc_15m_trend": "up"}
        self.assertNotEqual(brain.decide(eligible_state(), market="crypto", btc_regime=regime, current_price=100)["recommendation"], "BUY_LIMIT")
    def test_invalid_rr_geometry_rejected(self):
        with self.assertRaises(brain.BrainError): brain.compute_rr(100, 95, 99, 110, "buy")
    def test_net_rr_includes_costs(self):
        result = brain.compute_rr(100, 95, 105, 110, "buy")
        self.assertLess(result["rr_tp1"], 1)
    def test_insufficient_data_does_not_crash(self):
        with patch.object(brain, "fetch_candles", return_value=[]):
            result = brain.inspect("RELIANCE", use_kronos=False)
        self.assertEqual(result["decision"]["recommendation"], "AVOID")
    def test_cost_consumed_targets_cannot_produce_an_order(self):
        state = eligible_state()
        state["dealing_range"].update(low=99.99, high=100.03, equilibrium=100.01)
        with patch.object(brain, "fetch_candles", return_value=[candle(i) for i in range(12)]), patch.object(brain.smc, "analyze", return_value=state):
            result = brain.inspect("A", budget=1000, use_kronos=False)
        self.assertEqual(result["decision"]["recommendation"], "AVOID")
        self.assertNotIn("broker_payload", result)

    def test_malformed_ledger_reports_unavailable(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "self_test_ledger.json").write_text(json.dumps({"trades": [None]}))
            result = brain.get_self_test_record("A", folder)
        self.assertFalse(result["available"])
        self.assertIn("trades list", result["error"])

    def test_no_crypto_equity_broker_payload(self):
        with patch("trader_india_utils.fetch_crypto_ohlcv", return_value=[candle(i) for i in range(12)]), patch.object(brain.smc, "analyze", return_value=eligible_state()), patch.object(brain, "decide", return_value={"recommendation": "BUY_LIMIT", "reasoning": []}), patch.object(brain, "check_btc_macro_regime", return_value={}):
            result = brain.inspect("BTC-INR", budget=1000, use_kronos=False, market="crypto")
        self.assertNotIn("broker_payload", result)
    def test_selftest_honors_selected_state_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            trade = {"symbol": "A", "model": "M2_FIRST_OB", "status": "tp1_hit", "pnl": 2, "simulation_version": 2}
            Path(folder, "self_test_ledger.json").write_text(json.dumps({"trades": [trade]}))
            result = brain.get_self_test_record("A", folder)
        self.assertEqual(result["closed"], 1)
        self.assertEqual(result["win_rate"], 1)


if __name__ == "__main__": unittest.main()
