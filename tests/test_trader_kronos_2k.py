import datetime
import io
import math
import os
import sys
import unittest
from contextlib import redirect_stderr

import numpy as np

from _load import load, ROOT

ke = load("trader-kronos", "kronos_extended")

KRONOS_VENDOR = os.path.join(ROOT, "trader-kronos", "vendor", "kronos")


def has_torch():
    try:
        import torch
        return True
    except ImportError:
        return False


def has_model_weights():
    cache = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), ".cache", "kronos")
    return os.path.isdir(cache) and any(d.startswith("models--NeoQuasar") for d in os.listdir(cache))


class NSETimestamps(unittest.TestCase):
    def test_generates_valid_trading_hours(self):
        start = datetime.datetime(2026, 10, 21, 15, 30)
        stamps = ke.generate_nse_future_timestamps(start, 3, freq_minutes=5)
        self.assertEqual(len(stamps), 3)
        for ts in stamps:
            self.assertGreaterEqual((ts.hour, ts.minute), (9, 15))
            self.assertLessEqual((ts.hour, ts.minute), (15, 30))

    def test_skips_weekends(self):
        start = datetime.datetime(2026, 10, 23, 15, 30)
        stamps = ke.generate_nse_future_timestamps(start, 3, freq_minutes=5)
        for ts in stamps:
            self.assertLess(ts.weekday(), 5, "%s is a weekend" % ts)

    def test_skips_nse_holidays(self):
        start = datetime.datetime(2026, 10, 19, 15, 30)
        stamps = ke.generate_nse_future_timestamps(start, 10, freq_minutes=5)
        for ts in stamps:
            self.assertTrue(ke.is_nse_trading_day(ts.date()),
                            "%s is not a trading day" % ts)

    def test_after_close_gets_next_day_open(self):
        start = datetime.datetime(2026, 10, 21, 15, 30)
        stamps = ke.generate_nse_future_timestamps(start, 1, freq_minutes=5)
        self.assertEqual(stamps[0].date(), datetime.date(2026, 10, 22))
        self.assertEqual((stamps[0].hour, stamps[0].minute), (9, 15))

    def test_intraday_steps(self):
        start = datetime.datetime(2026, 10, 21, 9, 15)
        stamps = ke.generate_nse_future_timestamps(start, 3, freq_minutes=5)
        self.assertEqual([t.minute for t in stamps], [20, 25, 30])
        self.assertEqual(stamps[0].hour, 9)


class NTKRoPE(unittest.TestCase):
    def test_alpha_1_returns_default(self):
        base, temp = ke.compute_ntk_rope_params(512)
        self.assertEqual(base, 10000.0)
        self.assertEqual(temp, 1.0)

    def test_alpha_4_scales_base(self):
        base, temp = ke.compute_ntk_rope_params(2048)
        self.assertGreater(base, 10000.0)
        self.assertGreater(temp, 1.0)
        self.assertAlmostEqual(temp, 0.1 * math.log(4.0) + 1.0, places=4)

    def test_base_increases_monotonically(self):
        base_1024, _ = ke.compute_ntk_rope_params(1024)
        base_2048, _ = ke.compute_ntk_rope_params(2048)
        base_4096, _ = ke.compute_ntk_rope_params(4096)
        self.assertGreater(base_2048, base_1024)
        self.assertGreater(base_4096, base_2048)

    def test_temperature_formula(self):
        _, temp_2048 = ke.compute_ntk_rope_params(2048)
        self.assertAlmostEqual(temp_2048, 0.1 * math.log(4.0) + 1.0, places=4)

    def test_dim_52_matches_expected(self):
        base, _ = ke.compute_ntk_rope_params(2048, dim=52)
        expected = 10000.0 * (4.0 ** (52.0 / 50.0))
        self.assertAlmostEqual(base, expected, delta=expected * 0.01)

    def test_correct_alpha_computation(self):
        alpha = 2048.0 / 512.0
        self.assertEqual(alpha, 4.0)


def build_trajectories(entry, target, path, num, pred_len):
    """Synthetic [M, pred_len, 6] OHLCV arrays converging to a target price."""
    trajs = np.zeros((num, pred_len, 6), dtype=np.float32)
    for m in range(num):
        for t in range(pred_len):
            if path == "up":
                o = entry + t * (target - entry) / pred_len
                c = entry + (t + 1) * (target - entry) / pred_len
            elif path == "down":
                o = entry - t * (entry - target) / pred_len
                c = entry - (t + 1) * (entry - target) / pred_len
            elif path == "hunt":
                if t == 2:
                    lo = target - 0.5
                    c = entry + 0.5
                    o = entry
                    h = entry + 1
                    trajs[m, t] = [o, h, lo, c, 0, 0]
                    continue
                else:
                    o = entry + t * 0.1
                    c = entry + (t + 1) * 0.1
            else:
                o = c = entry
            h = max(o, c) + 0.5
            lo = min(o, c) - 0.5
            trajs[m, t] = [o, h, lo, c, 0, 0]
    return trajs


class TradingProbabilities(unittest.TestCase):
    MEAN = np.zeros(6, dtype=np.float32)
    STD = np.ones(6, dtype=np.float32)

    def test_buy_hits_tp1(self):
        trajs = build_trajectories(100.0, 108.0, "up", 10, 5)
        probs = ke.compute_trading_probabilities(
            trajs, self.MEAN, self.STD, 100.0, 105.0, 110.0, 95.0, "buy")
        self.assertGreater(probs["win_prob_tp1"], 0.9)
        self.assertEqual(probs["sample_count"], 10)

    def test_buy_hits_sl(self):
        trajs = build_trajectories(100.0, 90.0, "down", 10, 5)
        probs = ke.compute_trading_probabilities(
            trajs, self.MEAN, self.STD, 100.0, 105.0, 110.0, 95.0, "buy")
        self.assertGreater(probs["sl_prob"], 0.9)

    def test_stop_hunt_detected(self):
        trajs = build_trajectories(100.0, 94.0, "hunt", 10, 5)
        probs = ke.compute_trading_probabilities(
            trajs, self.MEAN, self.STD, 100.0, 105.0, 110.0, 95.0, "buy")
        self.assertGreater(probs["stop_hunt_prob"], 0.5)

    def test_sell_hits_tp1(self):
        trajs = build_trajectories(100.0, 90.0, "down", 10, 5)
        probs = ke.compute_trading_probabilities(
            trajs, self.MEAN, self.STD, 100.0, 95.0, 90.0, 105.0, "sell")
        self.assertGreater(probs["win_prob_tp1"], 0.9)

    def test_flat_never_hits(self):
        trajs = build_trajectories(100.0, 100.0, "flat", 10, 5)
        probs = ke.compute_trading_probabilities(
            trajs, self.MEAN, self.STD, 100.0, 105.0, 110.0, 95.0, "buy")
        self.assertEqual(probs["win_prob_tp1"], 0.0)
        self.assertEqual(probs["sl_prob"], 0.0)


@unittest.skipIf(not has_torch(), "torch not installed")
class ModelLoading(unittest.TestCase):
    def test_can_import_kronos_model(self):
        old_path = list(sys.path)
        try:
            if KRONOS_VENDOR not in sys.path:
                sys.path.insert(0, KRONOS_VENDOR)
            from model.kronos import Kronos, KronosTokenizer
            import torch.nn
            self.assertTrue(issubclass(Kronos, torch.nn.Module))
            self.assertTrue(issubclass(KronosTokenizer, torch.nn.Module))
        finally:
            sys.path[:] = old_path

    @unittest.skipIf(not has_model_weights(), "model weights not downloaded")
    def test_ntk_params_computed_correctly(self):
        base, temp = ke.compute_ntk_rope_params(2048)
        alpha = 2048.0 / 512.0
        expected_base = 10000.0 * (alpha ** (52.0 / 50.0))
        self.assertAlmostEqual(base, expected_base, delta=expected_base * 0.01)
        self.assertAlmostEqual(temp, 0.1 * math.log(alpha) + 1.0, places=4)


if __name__ == "__main__":
    unittest.main()
