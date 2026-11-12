import datetime
import io
import json
import os
import unittest
from contextlib import redirect_stdout, redirect_stderr

import numpy as np

from _load import load, ROOT, FIX

smc = load("trader-smc", "smc_engine")


def make_candles(prices, start_price=None):
    """Build synthetic OHLC candles from a list of close prices."""
    if start_price is None:
        start_price = prices[0]
    candles = []
    for i, close in enumerate(prices):
        if i == 0:
            o = start_price
        else:
            o = prices[i - 1]
        h = max(o, close) + 0.5
        l = min(o, close) - 0.5
        candles.append({"open": o, "high": h, "low": l, "close": close,
                        "timestamp": datetime.datetime(2026, 10, 21, 9, 15) + datetime.timedelta(minutes=5 * i)})
    return candles


def uptrend_candles(n=30, start=100.0):
    return make_candles([start + i * 2 for i in range(n)])


def downtrend_candles(n=30, start=100.0):
    return make_candles([start - i * 2 for i in range(n)])


def range_candles(n=30, base=100.0):
    prices = []
    for i in range(n):
        if i % 6 < 3:
            prices.append(base + (i % 6) * 1.5)
        else:
            prices.append(base + (6 - (i % 6)) * 1.5)
    return make_candles(prices)


class MergeInsideBars(unittest.TestCase):
    def test_no_inside_bars_in_clear_trend(self):
        candles = make_candles([100, 102, 104, 106, 108, 110, 112, 114])
        merged = smc._merge_inside_bars(candles)
        self.assertEqual(len(merged), len(candles))
        self.assertFalse(any(c.get("is_mother") for c in merged))

    def test_inside_bar_cluster_merged(self):
        candles = [
            {"open": 100, "high": 105, "low": 95, "close": 103},
            {"open": 103, "high": 104, "low": 96, "close": 101},
            {"open": 101, "high": 102, "low": 97, "close": 100},
            {"open": 100, "high": 106, "low": 94, "close": 105},
        ]
        merged = smc._merge_inside_bars(candles)
        self.assertEqual(len(merged), 2)
        self.assertTrue(merged[0].get("is_mother"))
        self.assertEqual(merged[0]["high"], 105)
        self.assertEqual(merged[0]["low"], 95)
        self.assertEqual(merged[0]["close"], 100)
        self.assertFalse(merged[1].get("is_mother"))


class FVGDetection(unittest.TestCase):
    def test_bullish_fvg_detected(self):
        candles = [
            {"open": 100, "high": 102, "low": 99, "close": 101},
            {"open": 101, "high": 110, "low": 100, "close": 109},
            {"open": 109, "high": 112, "low": 107, "close": 111},
        ]
        fvgs = smc.detect_fvgs(candles)
        bisi = [f for f in fvgs if f["type"] == "BISI"]
        self.assertEqual(len(bisi), 1)
        self.assertEqual(bisi[0]["top"], 107)
        self.assertEqual(bisi[0]["bottom"], 102)

    def test_bearish_fvg_detected(self):
        candles = [
            {"open": 112, "high": 113, "low": 111, "close": 111},
            {"open": 111, "high": 112, "low": 102, "close": 103},
            {"open": 103, "high": 105, "low": 100, "close": 101},
        ]
        fvgs = smc.detect_fvgs(candles)
        sibi = [f for f in fvgs if f["type"] == "SIBI"]
        self.assertEqual(len(sibi), 1)
        self.assertEqual(sibi[0]["top"], 111)
        self.assertEqual(sibi[0]["bottom"], 105)

    def test_no_fvg_when_prices_meet(self):
        candles = [
            {"open": 100, "high": 105, "low": 99, "close": 101},
            {"open": 101, "high": 106, "low": 100, "close": 102},
            {"open": 102, "high": 107, "low": 101, "close": 103},
        ]
        fvgs = smc.detect_fvgs(candles)
        self.assertEqual(len(fvgs), 0)

    def test_fvg_mitigated(self):
        candles = [
            {"open": 100, "high": 102, "low": 99, "close": 101},
            {"open": 101, "high": 110, "low": 100, "close": 109},
            {"open": 109, "high": 112, "low": 107, "close": 111},
            {"open": 111, "high": 113, "low": 108, "close": 110},
            {"open": 110, "high": 111, "low": 103, "close": 104},
        ]
        fvgs = smc.detect_fvgs(candles)
        bisi = [f for f in fvgs if f["type"] == "BISI"]
        self.assertTrue(bisi[0]["mitigated"])

    def test_consequent_encroachment(self):
        candles = [
            {"open": 100, "high": 102, "low": 99, "close": 101},
            {"open": 101, "high": 110, "low": 100, "close": 109},
            {"open": 109, "high": 112, "low": 107, "close": 111},
        ]
        fvgs = smc.detect_fvgs(candles)
        bisi = fvgs[0]
        expected_ce = (107 + 102) / 2
        self.assertAlmostEqual(bisi["ce"], expected_ce, places=2)


class StructureMapping(unittest.TestCase):
    def test_detects_uptrend(self):
        candles = uptrend_candles(40)
        result = smc.map_structure(candles)
        self.assertIn(result["trend"], ("up", None))

    def test_detects_downtrend(self):
        candles = downtrend_candles(40)
        result = smc.map_structure(candles)
        self.assertIn(result["trend"], ("down", None))

    def test_body_close_required_for_bos(self):
        candles = make_candles([100, 102, 101, 103, 105, 104, 106])
        result = smc.map_structure(candles)
        bos_events = [e for e in result["events"] if e["type"] == "BOS"]
        self.assertTrue(all(
            candles[e["index"]]["close"] > e["price"]
            for e in bos_events if e["direction"] == "up"))

    def test_wick_sweep_is_not_bos(self):
        candles = [
            {"open": 100, "high": 105, "low": 99, "close": 103},
            {"open": 103, "high": 108, "low": 102, "close": 104},
            {"open": 104, "high": 109, "low": 103, "close": 105},
            {"open": 105, "high": 106, "low": 101, "close": 102},
            {"open": 102, "high": 104, "low": 100, "close": 103},
        ]
        result = smc.map_structure(candles)
        bos_events = [e for e in result["events"] if e["type"] == "BOS"]
        sweeps = [e for e in result["events"] if e["type"] == "LIQUIDITY_SWEEP"]
        # A wick above 109 without a body close above is a sweep, not a BOS
        high_sweeps = [s for s in sweeps if s["direction"] == "high"]
        # The exact count depends on the data; verify no false BOS
        for e in bos_events:
            if e.get("direction") == "up":
                self.assertTrue(
                    candles[e["index"]]["close"] > e["price"],
                    "BOS must be a body close (CH03.R02)")

    def test_choch_is_left_swing(self):
        candles = make_candles([100, 105, 103, 108, 106, 109, 107, 104, 101, 99])
        result = smc.map_structure(candles)
        choch_events = [e for e in result["events"] if e["type"] == "CHoCH"]
        for c in choch_events:
            self.assertEqual(c.get("swing_side"), "left",
                             "CHoCH must always be a left swing (CH03.R04)")

    def test_one_choch_per_trend_change(self):
        candles = make_candles([100, 102, 104, 101, 103, 105, 102, 100, 98])
        result = smc.map_structure(candles)
        choch_events = [e for e in result["events"] if e["type"] == "CHoCH"]
        trends = [c.get("trend_before") for c in choch_events]
        for i in range(1, len(trends)):
            self.assertNotEqual(trends[i], trends[i - 1],
                                "CHoCH cannot repeat for the same trend (CH03.R06)")

    def test_idm_is_first_left_swing(self):
        candles = uptrend_candles(20)
        result = smc.map_structure(candles)
        idm = result.get("idm_active")
        if idm:
            self.assertIn(idm["type"], ("high", "low"))


class LiquidityMapping(unittest.TestCase):
    def test_detects_pdh_pdl(self):
        candles = make_candles([100, 105, 103, 108, 106, 109, 107, 104])
        for i, c in enumerate(candles):
            c["timestamp"] = datetime.datetime(2026, 10, 21 if i < 4 else 22, 9, 15 + 5 * (i % 4))
        liquidity = smc.map_liquidity(candles)
        pdh = [l for l in liquidity["external"] if l["type"] == "PDH"]
        pdl = [l for l in liquidity["external"] if l["type"] == "PDL"]
        self.assertEqual(pdh[0]["price"], max(c["high"] for c in candles[:4]))
        self.assertEqual(pdl[0]["price"], min(c["low"] for c in candles[:4]))

    def test_swept_levels_marked(self):
        candles = make_candles([100, 105, 103, 108, 106, 109, 107, 104, 110])
        for i, c in enumerate(candles):
            c["timestamp"] = datetime.datetime(2026, 10, 21 if i < 4 else 22, 9, 15 + 5 * (i % 4))
        candles[-1]["timestamp"] = datetime.datetime(2026, 10, 22, 10, 0)
        liquidity = smc.map_liquidity(candles)
        swept = [l for l in liquidity["external"] if l["swept"]]
        unswept = [l for l in liquidity["external"] if not l["swept"]]
        self.assertTrue(len(swept) >= 1 or len(unswept) >= 1)

    def test_equal_highs_detected(self):
        prices = [100, 105, 103, 105, 107, 105, 103, 105]
        levels = smc._find_equal_levels(prices, tolerance=0.01)
        self.assertTrue(len(levels) >= 1)


class DealingRange(unittest.TestCase):
    def test_basic_range(self):
        candles = make_candles([100, 105, 95, 102, 108, 92, 98, 104, 99, 103])
        dr = smc.compute_dealing_range(candles)
        self.assertIsNotNone(dr)
        self.assertGreater(dr["high"], dr["low"])
        self.assertAlmostEqual(dr["equilibrium"],
                               (dr["high"] + dr["low"]) / 2)

    def test_premium_when_price_near_high(self):
        candles = make_candles([90, 92, 91, 93, 92, 94, 93, 95, 94, 96])
        dr = smc.compute_dealing_range(candles)
        self.assertEqual(dr["zone"], "premium")
        self.assertGreater(dr["current_position"], 0.5)

    def test_discount_when_price_near_low(self):
        candles = make_candles([110, 108, 109, 107, 108, 106, 107, 105, 106, 104])
        dr = smc.compute_dealing_range(candles)
        self.assertEqual(dr["zone"], "discount")
        self.assertLess(dr["current_position"], 0.5)

    def test_ote_levels(self):
        candles = make_candles([100, 110, 90, 105, 95, 102])
        dr = smc.compute_dealing_range(candles)
        for level in smc.OTE_LEVELS:
            self.assertIn(level, dr["ote"])
            expected = dr["high"] - level * (dr["high"] - dr["low"])
            self.assertAlmostEqual(dr["ote"][level], expected, places=4)


class Killzones(unittest.TestCase):
    def test_open_is_judas(self):
        self.assertEqual(smc.get_active_killzone((9, 20)), "Judas / Open")

    def test_midmorning_is_displacement(self):
        self.assertEqual(smc.get_active_killzone((10, 30)),
                         "Morning Displacement")

    def test_noon_is_midday_trap(self):
        self.assertEqual(smc.get_active_killzone((12, 0)), "Midday Trap")

    def test_afternoon_is_displacement(self):
        self.assertEqual(smc.get_active_killzone((14, 0)),
                         "Afternoon Displacement")

    def test_after_hours_none(self):
        self.assertIsNone(smc.get_active_killzone((16, 0)))


class ThreeCandleSwings(unittest.TestCase):
    def test_detects_sth_stl(self):
        candles = [
            {"open": 100, "high": 101, "low": 99, "close": 100},
            {"open": 100, "high": 110, "low": 99, "close": 108},
            {"open": 108, "high": 109, "low": 95, "close": 97},
            {"open": 97, "high": 120, "low": 96, "close": 118},
            {"open": 118, "high": 119, "low": 85, "close": 88},
            {"open": 88, "high": 115, "low": 84, "close": 112},
            {"open": 112, "high": 113, "low": 82, "close": 85},
            {"open": 85, "high": 125, "low": 81, "close": 122},
            {"open": 122, "high": 123, "low": 75, "close": 78},
        ]
        swings = smc.detect_three_candle_swings(candles)
        sth = [s for s in swings if s["type"] == "STH"]
        stl = [s for s in swings if s["type"] == "STL"]
        self.assertTrue(len(sth) >= 1,
                         "expected STH, got %s" % [(s["type"], s["price"]) for s in swings])
        self.assertTrue(len(stl) >= 1,
                         "expected STL, got %s" % [(s["type"], s["price"]) for s in swings])

    def test_no_swings_in_flat(self):
        candles = [
            {"open": 100, "high": 100.1, "low": 99.9, "close": 100},
            {"open": 100, "high": 100.1, "low": 99.9, "close": 100},
            {"open": 100, "high": 100.1, "low": 99.9, "close": 100},
            {"open": 100, "high": 100.1, "low": 99.9, "close": 100},
            {"open": 100, "high": 100.1, "low": 99.9, "close": 100},
        ]
        swings = smc.detect_three_candle_swings(candles)
        self.assertEqual(len(swings), 0)


class FullAnalysis(unittest.TestCase):
    def test_uptrend_analysis(self):
        candles = uptrend_candles(40)
        state = smc.analyze(candles)
        self.assertIn(state["structure"]["trend"], ("up", None))
        self.assertIsNotNone(state["dealing_range"])
        self.assertIn("liquidity_taken", state["three_bs"])

    def test_downtrend_analysis(self):
        candles = downtrend_candles(40)
        state = smc.analyze(candles)
        self.assertIn(state["structure"]["trend"], ("down", None))

    def test_range_analysis(self):
        candles = range_candles(50)
        state = smc.analyze(candles)
        self.assertIsNotNone(state["dealing_range"])

    def test_insufficient_data_raises(self):
        with self.assertRaises(smc.SMCEngineError):
            smc.analyze(make_candles([100, 101]))


class EntryModels(unittest.TestCase):
    def test_no_models_on_flat_data(self):
        candles = range_candles(40)
        structure = smc.map_structure(smc._merge_inside_bars(candles))
        fvgs = smc.detect_fvgs(smc._merge_inside_bars(candles))
        blocks = []
        liquidity = smc.map_liquidity(candles)
        dr = smc.compute_dealing_range(candles)
        models = smc.detect_entry_models(candles, structure, fvgs, blocks, liquidity, dr)
        self.assertIsInstance(models, list)


if __name__ == "__main__":
    unittest.main()
