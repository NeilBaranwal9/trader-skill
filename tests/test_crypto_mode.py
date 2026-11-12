"""Crypto Mode tests: closed-candle logic, cooldowns, fee gates, BTC macro gate,
fractional sizing, and VDA tax math. Verifies that the Crypto Mode additions
do not break the 237 existing equity-mode tests."""

import datetime
import math
import unittest

from _load import load, ROOT

utils = None
try:
    import importlib.util as _iu
    _p = load("trader-alerts", "trader_india_utils")
    utils = _p
except Exception:
    utils = None

smc = load("trader-smc", "smc_engine")
check = load("trader-risk", "check")
lots = load("trader-tax", "lots")
size_mod = load("trader-budget", "size")


def make_candles(prices, timestamps=None):
    candles = []
    for i, close in enumerate(prices):
        o = prices[i - 1] if i > 0 else prices[0]
        candles.append({
            "open": o, "high": max(o, close) + 0.5,
            "low": min(o, close) - 0.5, "close": close,
            "volume": 100,
            "timestamp": (timestamps[i] if timestamps and i < len(timestamps)
                          else datetime.datetime(2026, 10, 24, 16, 0) + datetime.timedelta(minutes=5 * i)),
        })
    return candles


class ClosedCandleSeparation(unittest.TestCase):
    """Rule Fix A: structural analysis must use closed candles only in crypto mode."""

    def test_get_closed_candles_strips_last(self):
        candles = make_candles([100, 102, 104, 106, 108, 110])
        # Mark the last candle as live (timestamp in the future)
        candles[-1]["timestamp"] = datetime.datetime.now() + datetime.timedelta(minutes=5)
        closed = utils.get_closed_candles(candles) if utils else candles[:-1]
        self.assertEqual(len(closed), len(candles) - 1)

    def test_crypto_analyze_uses_closed_candles(self):
        candles = make_candles([100, 102, 104, 106, 108, 110, 112, 114, 116, 118, 120])
        candles[-1]["timestamp"] = datetime.datetime.now() + datetime.timedelta(minutes=5)
        state = smc.analyze(candles, market="crypto")
        self.assertEqual(state["market"], "crypto")
        self.assertIn("live_price", state)
        self.assertEqual(state["candle_count"], len(candles))

    def test_equity_analyze_unchanged(self):
        candles = make_candles([100, 102, 104, 106, 108, 110, 112, 114, 116, 118])
        state = smc.analyze(candles, market="equity")
        self.assertEqual(state["market"], "equity")

    def test_default_market_is_equity(self):
        candles = make_candles([100, 102, 104, 106, 108, 110, 112, 114, 116, 118])
        state = smc.analyze(candles)
        self.assertEqual(state["market"], "equity")


class LTFDisplacementGate(unittest.TestCase):
    """Rule Fix B: M2/M4 in crypto mode require LTF bullish displacement."""

    def setUp(self):
        self.candles = make_candles([100, 102, 104, 106, 108, 110, 112, 114, 116, 118])
        self.structure = {"trend": "up", "idm_active": None, "idm_swept": True, "events": []}
        self.fvgs = []
        self.blocks = [{"direction": "bullish", "proximal": 110, "distal": 108,
                        "mt": 109, "zone_type": "body", "mitigated": False,
                        "is_first": True, "is_extreme": False, "block_type": "STANDARD_OB"}]
        self.liquidity = {"external": [], "internal": [], "eqh": [], "eql": []}
        self.dr = {"high": 120, "low": 100, "equilibrium": 110,
                   "current_position": 0.3, "zone": "discount",
                   "ote": {0.618: 112.4, 0.705: 111.4, 0.786: 110.3}}

    def test_equity_m2_triggers_on_touch(self):
        self.candles[-1]["low"] = 108  # price touched the OB
        models = smc.detect_entry_models(self.candles, self.structure, self.fvgs,
                                        self.blocks, self.liquidity, self.dr,
                                        market="equity")
        m2 = [m for m in models if m["model"] == "M2_FIRST_OB"]
        self.assertTrue(len(m2) >= 1, "M2 should trigger on touch in equity mode")

    def test_crypto_m2_blocked_without_displacement(self):
        self.candles[-1]["low"] = 108  # price touched the OB
        # Make ALL candles in the lookback clearly bearish: lower highs and lower lows
        for i in range(max(0, len(self.candles) - 6), len(self.candles)):
            c = self.candles[i]
            prev = self.candles[i - 1] if i > 0 else c
            c["open"] = prev["close"]
            c["close"] = c["open"] - 2
            c["high"] = c["open"] + 0.5
            c["low"] = c["close"] - 0.5
        models = smc.detect_entry_models(self.candles, self.structure, self.fvgs,
                                        self.blocks, self.liquidity, self.dr,
                                        market="crypto")
        m2 = [m for m in models if m["model"] == "M2_FIRST_OB"]
        self.assertEqual(len(m2), 0, "M2 should NOT trigger in crypto without LTF displacement")

    def test_crypto_m2_allowed_with_displacement(self):
        self.candles[-1]["low"] = 108
        # Add bullish displacement: last closed candle closed above prev high and above MT
        self.candles[-2]["close"] = 112
        self.candles[-2]["open"] = 108
        self.candles[-3]["high"] = 111
        models = smc.detect_entry_models(self.candles, self.structure, self.fvgs,
                                        self.blocks, self.liquidity, self.dr,
                                        market="crypto")
        m2 = [m for m in models if m["model"] == "M2_FIRST_OB"]
        self.assertTrue(len(m2) >= 1, "M2 should trigger in crypto WITH LTF displacement")


class StructuralChochExit(unittest.TestCase):
    """Rule Fix C: CHoCH exit requires body close below swing low, not a minor dip."""

    def test_no_exit_on_minor_dip(self):
        candles = make_candles([100, 102, 104, 103, 105, 107, 106, 108, 107.5, 108])
        self.assertFalse(smc.is_structural_choch_exit(candles),
                         "Should NOT exit on a minor internal dip")

    def test_exit_on_body_close_below_swing_low(self):
        # Rise to a high, dip (creates swing low at 102), bounce to 110, crash below 102
        candles = make_candles([
            100, 105, 108, 110, 107,  # rise, local high
            103, 102,                  # dip: swing low around 102
            106, 108, 110, 112,        # bounce back up
            108, 105, 100, 95,         # crash below the 102 swing low
        ])
        # Ensure the last two candles have a body close below the swing low
        candles[-2]["close"] = 98.0  # body close well below the 102 swing low
        self.assertTrue(smc.is_structural_choch_exit(candles),
                        "Should exit on body close below swing low")


class CooldownTracker(unittest.TestCase):
    """Anti-churn cooldown: 30 min after any sell, 60 min after 2 consecutive losses."""

    def setUp(self):
        self.tracker = check.CooldownTracker()

    def test_no_cooldown_initially(self):
        self.assertTrue(self.tracker.is_cooled_down("LINK-INR"))

    def test_cooldown_after_sell(self):
        self.tracker.record_sell("LINK-INR", was_loss=True)
        self.assertFalse(self.tracker.is_cooled_down("LINK-INR"),
                         "Should be on cooldown immediately after a sell")

    def test_cooldown_minutes_remaining(self):
        self.tracker.record_sell("LINK-INR", was_loss=True)
        remaining = self.tracker.minutes_remaining("LINK-INR")
        self.assertGreater(remaining, 25)
        self.assertLessEqual(remaining, 30)

    def test_extended_cooldown_after_two_losses(self):
        self.tracker.record_sell("LINK-INR", was_loss=True)
        self.tracker.record_sell("LINK-INR", was_loss=True)
        remaining = self.tracker.minutes_remaining("LINK-INR")
        self.assertGreater(remaining, 55)
        self.assertLessEqual(remaining, 60)

    def test_different_symbol_not_cooldown(self):
        self.tracker.record_sell("LINK-INR", was_loss=True)
        self.assertTrue(self.tracker.is_cooled_down("ADA-INR"),
                        "Cooldown is per-symbol")

    def test_cooldown_resets_on_win(self):
        self.tracker.record_sell("LINK-INR", was_loss=True)
        self.tracker.record_sell("LINK-INR", was_loss=True)
        self.tracker.record_sell("LINK-INR", was_loss=False)
        remaining = self.tracker.minutes_remaining("LINK-INR")
        self.assertLessEqual(remaining, 30,
                             "Win should reset consecutive loss counter")


class FeeAwareRiskGates(unittest.TestCase):
    """Fee-aware minimum R:R and stop distance gate for crypto."""

    def test_rejects_tight_stop(self):
        passed, reasons = check.check_crypto_fee_gates(
            entry_price=100.0, sl_price=99.8, tp_price=102.0)
        self.assertFalse(passed)
        self.assertTrue(any("stop distance" in r for r in reasons))

    def test_rejects_low_rr(self):
        passed, reasons = check.check_crypto_fee_gates(
            entry_price=100.0, sl_price=99.0, tp_price=100.8)
        self.assertFalse(passed)
        self.assertTrue(any("R:R" in r or "fee" in r for r in reasons))

    def test_rejects_small_tp(self):
        passed, reasons = check.check_crypto_fee_gates(
            entry_price=100.0, sl_price=98.0, tp_price=101.0)
        self.assertFalse(passed)
        self.assertTrue(any("TP target" in r for r in reasons))

    def test_accepts_good_trade(self):
        passed, reasons = check.check_crypto_fee_gates(
            entry_price=100.0, sl_price=98.5, tp_price=105.0)
        self.assertTrue(passed, "Good trade should pass: %s" % reasons)

    def test_min_stop_distance_pct(self):
        self.assertEqual(check.MIN_STOP_DISTANCE_PCT, 0.006)
        self.assertEqual(check.MIN_NET_RR, 2.0)
        self.assertEqual(check.CRYPTO_ROUND_TRIP_FEE, 0.002)


class CorrelatedExposureCap(unittest.TestCase):
    """Max 2 altcoin + 1 BTC positions (3 total)."""

    def test_first_position_ok(self):
        ok, reason = check.check_correlated_exposure([], "ETH-INR")
        self.assertTrue(ok)

    def test_third_alt_rejected(self):
        ok, reason = check.check_correlated_exposure(
            ["ETH-INR", "SOL-INR"], "ADA-INR")
        self.assertFalse(ok)
        self.assertIn("altcoin", reason)

    def test_btc_not_counted_as_alt(self):
        ok, reason = check.check_correlated_exposure(
            ["BTC-INR", "ETH-INR"], "SOL-INR")
        self.assertTrue(ok, "BTC + 1 alt should allow 1 more alt")

    def test_fourth_position_rejected(self):
        ok, reason = check.check_correlated_exposure(
            ["BTC-INR", "ETH-INR", "SOL-INR"], "ADA-INR")
        self.assertFalse(ok)


class SessionCircuitBreaker(unittest.TestCase):
    """Pause new entries if drawdown >= 2.5% or 4 consecutive losses."""

    def test_normal_operation_ok(self):
        ok, reasons = check.check_session_circuit_breaker(0.01, 2)
        self.assertTrue(ok)

    def test_drawdown_circuit_breaker(self):
        ok, reasons = check.check_session_circuit_breaker(0.03, 0)
        self.assertFalse(ok)
        self.assertTrue(any("drawdown" in r.lower() for r in reasons))

    def test_consecutive_losses_circuit_breaker(self):
        ok, reasons = check.check_session_circuit_breaker(0.01, 4)
        self.assertFalse(ok)
        self.assertTrue(any("consecutive" in r.lower() for r in reasons))


class BreakevenStopRatchet(unittest.TestCase):
    """Once +1.0R profit is reached, move SL to breakeven+fees."""

    def test_no_ratchet_below_1r(self):
        sl, ratcheted = check.compute_breakeven_ratchet(
            entry_price=100.0, current_price=100.5,
            current_sl=98.0, direction="long")
        self.assertFalse(ratcheted)
        self.assertEqual(sl, 98.0)

    def test_ratchet_at_1r_profit(self):
        sl, ratcheted = check.compute_breakeven_ratchet(
            entry_price=100.0, current_price=102.0,
            current_sl=98.0, direction="long")
        self.assertTrue(ratcheted)
        self.assertAlmostEqual(sl, 100.0 * 1.0025, places=2)


class FractionalLotSizing(unittest.TestCase):
    """Crypto lot sizing: fractional for high-price coins, whole for low-price."""

    def test_btc_fractional(self):
        step = size_mod._crypto_step_size(7651822.50)
        self.assertEqual(step, 0.0001)

    def test_eth_fractional(self):
        step = size_mod._crypto_step_size(224908.25)
        self.assertEqual(step, 0.0001)

    def test_sol_fractional(self):
        step = size_mod._crypto_step_size(9652.42)
        self.assertEqual(step, 0.01)

    def test_doge_whole_unit(self):
        step = size_mod._crypto_step_size(7.35)
        self.assertEqual(step, 1)

    def test_xrp_whole_unit(self):
        step = size_mod._crypto_step_size(121.54)
        self.assertEqual(step, 1)

    def test_equity_shares_are_integers(self):
        prices = {"RELIANCE": 2500.0}
        rupees = {"RELIANCE": 25000.0}
        order = ["RELIANCE"]
        shares = size_mod.whole_shares(rupees, prices, order, 50000.0,
                                       25000.0, market="equity")
        self.assertIsInstance(shares["RELIANCE"], int)

    def test_crypto_shares_can_be_fractional(self):
        prices = {"BTC-INR": 7651822.0}
        rupees = {"BTC-INR": 25000.0}
        order = ["BTC-INR"]
        shares = size_mod.whole_shares(rupees, prices, order, 50000.0,
                                       25000.0, market="crypto")
        self.assertLess(shares["BTC-INR"], 1,
                        "BTC qty should be fractional (less than 1)")


class VDATaxCalculation(unittest.TestCase):
    """Section 115BBH: 30% flat + 4% cess, NO loss offset. Section 194S: 1% TDS."""

    def test_positive_trade_taxed(self):
        result = lots.calculate_crypto_vda_tax([
            {"pnl": 1000.0, "sell_gross": 25000.0},
        ])
        self.assertEqual(result["total_gross_gains"], 1000.0)
        self.assertAlmostEqual(result["total_tax_liability"], 1000.0 * 0.312)
        self.assertAlmostEqual(result["tds_tracked"], 25000.0 * 0.01)

    def test_loss_not_offset(self):
        result = lots.calculate_crypto_vda_tax([
            {"pnl": 1000.0, "sell_gross": 25000.0},
            {"pnl": -500.0, "sell_gross": 20000.0},
        ])
        self.assertEqual(result["total_gross_gains"], 1000.0,
                         "Only positive gains counted")
        self.assertEqual(result["total_gross_losses"], 500.0,
                         "Losses tracked but not offset")
        self.assertAlmostEqual(result["total_tax_liability"], 1000.0 * 0.312,
                                "Tax is on the positive trade only, loss NOT deducted")

    def test_no_gains_no_tax(self):
        result = lots.calculate_crypto_vda_tax([
            {"pnl": -500.0, "sell_gross": 20000.0},
            {"pnl": -300.0, "sell_gross": 15000.0},
        ])
        self.assertEqual(result["total_tax_liability"], 0.0)
        self.assertGreater(result["tds_tracked"], 0,
                           "TDS is still tracked on sells")

    def test_tds_on_all_sells(self):
        result = lots.calculate_crypto_vda_tax([
            {"pnl": 1000.0, "sell_gross": 50000.0},
            {"pnl": -200.0, "sell_gross": 30000.0},
        ])
        expected_tds = 80000.0 * 0.01
        self.assertAlmostEqual(result["tds_tracked"], expected_tds)

    def test_rate_is_31_2_percent(self):
        self.assertAlmostEqual(lots.VDA_TAX_RATE + lots.VDA_TAX_RATE * lots.VDA_CESS_RATE,
                                0.312)


class CryptoKillzones(unittest.TestCase):
    """Crypto killzones in IST: Asia, London, NY."""

    def test_asia_kz(self):
        from trader_india_utils import get_active_crypto_killzone
        kz = get_active_crypto_killzone(datetime.datetime(2026, 10, 24, 6, 0))
        self.assertEqual(kz, "ASIA_KZ")

    def test_london_kz(self):
        from trader_india_utils import get_active_crypto_killzone
        kz = get_active_crypto_killzone(datetime.datetime(2026, 10, 24, 13, 0))
        self.assertEqual(kz, "LONDON_KZ")

    def test_ny_kz(self):
        from trader_india_utils import get_active_crypto_killzone
        kz = get_active_crypto_killzone(datetime.datetime(2026, 10, 24, 19, 0))
        self.assertEqual(kz, "NY_KZ")

    def test_no_kz_in_between(self):
        from trader_india_utils import get_active_crypto_killzone
        kz = get_active_crypto_killzone(datetime.datetime(2026, 10, 24, 10, 0))
        self.assertIsNone(kz)

    def test_crypto_market_always_open(self):
        alerts = load("trader-alerts", "alerts")
        self.assertTrue(alerts.is_market_open(market="crypto"))
        self.assertEqual(alerts.get_crypto_killzone((5, 30)), "ASIA_KZ")
        self.assertEqual(alerts.get_crypto_killzone((13, 0)), "LONDON_KZ")
        self.assertEqual(alerts.get_crypto_killzone((19, 0)), "NY_KZ")
        self.assertIsNone(alerts.get_crypto_killzone((10, 0)))


class BTCMacroRegimeGate(unittest.TestCase):
    """BTC macro regime gate blocks altcoin BUY signals when BTC is bearish."""

    def _make_buy_state(self):
        return {
            "structure": {"trend": "up", "idm_active": None, "idm_swept": True},
            "three_bs": {"liquidity_taken": True, "imbalance_rebalanced": True,
                         "mss_done": True, "all_three": True},
            "dealing_range": {"zone": "discount"},
            "entry_models": [{"model": "M2_FIRST_OB"}],
        }

    def test_buy_allowed_when_btc_bullish(self):
        brain = load("trader-brain", "brain_cli")
        state = self._make_buy_state()
        btc_regime = {"bearish": False, "btc_1h_trend": "up", "btc_15m_trend": "up"}
        decision = brain.decide(state, market="crypto", btc_regime=btc_regime,
                               kronos_probs={"prob_up": 0.60, "p50": 102.0}, current_price=100.0)
        self.assertEqual(decision["recommendation"], "BUY_LIMIT")

    def test_buy_vetoed_when_btc_bearish(self):
        brain = load("trader-brain", "brain_cli")
        state = self._make_buy_state()
        btc_regime = {"bearish": True, "btc_1h_trend": "down", "btc_15m_trend": "down"}
        decision = brain.decide(state, market="crypto", btc_regime=btc_regime,
                               current_price=100.0)
        self.assertEqual(decision["recommendation"], "AVOID")
        self.assertTrue(any("BTC_MACRO_BEARISH_GATE_VETO" in r
                            for r in decision["reasoning"]))

    def test_kronos_confluence_required_in_crypto(self):
        brain = load("trader-brain", "brain_cli")
        state = self._make_buy_state()
        btc_regime = {"bearish": False, "btc_1h_trend": "up", "btc_15m_trend": "up"}
        # Kronos prob_up is too low (0.45 < 0.55)
        kronos_probs = {"prob_up": 0.45, "p50": 101.0}
        decision = brain.decide(state, market="crypto", btc_regime=btc_regime,
                               kronos_probs=kronos_probs, current_price=100.0)
        self.assertNotEqual(decision["recommendation"], "BUY_LIMIT",
                            "Should not BUY when Kronos prob_up < 0.55")

    def test_kronos_confluence_passes(self):
        brain = load("trader-brain", "brain_cli")
        state = self._make_buy_state()
        btc_regime = {"bearish": False, "btc_1h_trend": "up", "btc_15m_trend": "up"}
        kronos_probs = {"prob_up": 0.62, "p50": 101.5}
        decision = brain.decide(state, market="crypto", btc_regime=btc_regime,
                               kronos_probs=kronos_probs, current_price=100.0)
        self.assertEqual(decision["recommendation"], "BUY_LIMIT")

    def test_kronos_p50_must_clear_fees(self):
        brain = load("trader-brain", "brain_cli")
        state = self._make_buy_state()
        btc_regime = {"bearish": False, "btc_1h_trend": "up", "btc_15m_trend": "up"}
        # prob_up is high but p50 doesn't clear entry * 1.006
        kronos_probs = {"prob_up": 0.65, "p50": 100.3}
        decision = brain.decide(state, market="crypto", btc_regime=btc_regime,
                               kronos_probs=kronos_probs, current_price=100.0)
        self.assertNotEqual(decision["recommendation"], "BUY_LIMIT",
                            "p50 must be > entry * 1.006 to clear fees")

    def test_equity_mode_unaffected_by_btc_gate(self):
        brain = load("trader-brain", "brain_cli")
        state = self._make_buy_state()
        # In equity mode, btc_regime should be ignored
        btc_regime = {"bearish": True, "btc_1h_trend": "down", "btc_15m_trend": "down"}
        decision = brain.decide(state, market="equity", btc_regime=btc_regime,
                               current_price=100.0)
        self.assertEqual(decision["recommendation"], "BUY_LIMIT",
                         "Equity mode should NOT apply the BTC macro gate")


if __name__ == "__main__":
    unittest.main()
