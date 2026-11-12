#!/usr/bin/env python3
"""Rule-based decision synthesis for trader-brain.

The unified intelligence interface: when the user asks "Analyze RELIANCE",
"Should I buy INFY?", or "What do my indicators say on BANKNIFTY?", this
tool assembles the complete picture from every skill in the pack and
produces a single actionable recommendation with exact INR prices.

It never places an order. It produces a recommendation and a ready-to-
confirm broker payload; the actual order goes through /trader-risk and
/trader-broker with the user's explicit yes.
"""

import datetime as _dt
import json
import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_ROOT = os.path.dirname(_HERE)

from trader_india_utils import NSEClient, to_yf_ticker, inr, interval_seconds

SMC_PATH = os.path.join(_ROOT, "trader-smc")
KRONOS_PATH = os.path.join(_ROOT, "trader-kronos")
ORCH_PATH = os.path.join(_ROOT, "trader-orchestrator")

for _p in (SMC_PATH, KRONOS_PATH, ORCH_PATH):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import smc_engine as smc
    HAS_SMC = True
except ImportError:
    smc = None
    HAS_SMC = False

try:
    import kronos_extended as kronos
    HAS_KRONOS = hasattr(kronos, "KronosExtendedPredictor")
except ImportError:
    kronos = None
    HAS_KRONOS = False

try:
    import live_self_tester as tester
    HAS_TESTER = True
except ImportError:
    tester = None
    HAS_TESTER = False

STCG_RATE = 0.20
LTCG_RATE = 0.125
LTCG_EXEMPTION = 125000.0


class BrainError(Exception):
    pass


# ---------------------------------------------------------------- data assembly

def fetch_candles(symbol, interval="5m", period="1mo"):
    if not HAS_SMC:
        raise BrainError("trader-smc is required for candle analysis")
    return smc.fetch_candles(symbol, interval, period)

def get_institutional_footprint(symbol):
    """Report coverage accurately: no institutional feed is queried by this CLI."""
    return {"symbol": symbol, "available": False, "sources": [],
            "reason": "Run trader-copycat, trader-pelosi and trader-news separately for current disclosures; these feeds are not integrated into this decision."}

def get_self_test_record(symbol, orchestrator_state_dir=None, model=None):
    if not HAS_TESTER:
        return {"available": False, "reason": "trader-orchestrator is unavailable"}
    ledger_path = os.path.join(orchestrator_state_dir, "self_test_ledger.json") if orchestrator_state_dir else tester.LEDGER_PATH
    if not os.path.isfile(ledger_path):
        return {"available": False, "reason": "no self-test ledger yet"}
    try:
        with open(ledger_path, encoding="utf-8") as fh:
            ledger = json.load(fh)
        if not isinstance(ledger, dict) or not isinstance(ledger.get("trades"), list) or any(not isinstance(t, dict) for t in ledger["trades"]):
            raise ValueError("self-test ledger needs a trades list containing trade objects")
        relevant = [t for t in ledger.get("trades", []) if t.get("symbol") == symbol.upper()
                    and (model is None or t.get("model") == model)]
        trades = [t for t in relevant if t.get("simulation_version") == 2]
        closed = [t for t in trades if t.get("status") in ("tp1_hit", "tp2_hit", "sl_hit")]
        return {"available": bool(trades), "model": model, "trades": len(trades), "closed": len(closed),
                "legacy_excluded": len(relevant) - len(trades),
                "win_rate": round(sum(t.get("pnl", 0) > 0 for t in closed) / len(closed), 4) if closed else 0,
                "total_pnl": round(sum(t.get("pnl", 0) for t in closed), 2),
                "interpretation": "paper observations, one-share TP1 exits; no validated live expectancy"}
    except (OSError, ValueError, TypeError) as exc:
        return {"available": False, "error": str(exc)}

def compute_rr(entry, sl, tp1, tp2, direction, market="equity"):
    """Net reward/risk after an indicative delivery transaction-cost estimate."""
    if direction not in ("up", "down", "buy", "sell"):
        raise BrainError("direction must be buy or sell")
    if not all(math.isfinite(v) and v > 0 for v in (entry, sl, tp1, tp2)):
        raise BrainError("entry, stop and targets must be positive and finite")
    buy = direction in ("up", "buy")
    if not (sl < entry < tp1 <= tp2 if buy else tp2 <= tp1 < entry < sl):
        raise BrainError("stop and targets must be on the correct sides of entry")
    if market not in ("equity", "crypto"):
        raise BrainError("market must be equity or crypto")
    friction = (round(entry * 0.002, 2) if market == "crypto" else
                tester.round_trip_friction(entry) if HAS_TESTER else entry * 0.002220092)
    risk = abs(entry - sl)
    return {"rr_tp1": round((abs(tp1 - entry) - friction) / (risk + friction), 2),
            "rr_tp2": round((abs(tp2 - entry) - friction) / (risk + friction), 2),
            "risk_inr": round(risk, 2), "estimated_friction_inr": friction,
            "basis": ("illustrative crypto round-trip fee 0.2%; excludes VDA income tax, TDS cash effects and slippage" if market == "crypto" else
                      "estimated delivery charges; excludes income tax, broker-specific charges and slippage")}


def _execution_levels(state, current):
    dr = state.get("dealing_range") or {}
    trend = state["structure"]["trend"]
    if trend == "up":
        sl, tp1, tp2 = dr["low"], dr["equilibrium"], dr["high"]
        ote = dr.get("ote", {})
        target = ote.get(0.705, ote.get("0.705", current))
        entry = min(current, target)
    else:
        sl, tp1, tp2 = dr["high"], dr["equilibrium"], dr["low"]
        ote = dr.get("ote_sell", {})
        target = ote.get(0.705, ote.get("0.705", current))
        entry = max(current, target)
    return entry, sl, tp1, tp2

def decide(state, kronos_probs=None, self_test=None, current_price=None,
           market="equity", btc_regime=None):
    """The core decision: BUY_LIMIT, SELL_LIMIT, WAIT_FOR_IDM_SWEEP,
    WAIT_FOR_LTF_MSS, or AVOID. Grounded in the Playbook rules.

    When market == 'crypto', additionally applies:
    - BTC Macro Regime Gate: vetoes all altcoin BUY signals if BTC
      1H and 15m are both bearish (reason='BTC_MACRO_BEARISH_GATE_VETO').
    - Kronos+SMC Confluence: only emit BUY when BOTH SMC confirms an
      entry model AND Kronos shows prob_up >= 0.55 with
      p50_target > entry_price * 1.006."""
    if not state or not state.get("structure"):
        return {"recommendation": "AVOID", "reasoning": ["No valid structural analysis is available."]}
    trend = state["structure"]["trend"]
    idm_active = state["structure"].get("idm_active")
    idm_swept = state["structure"].get("idm_swept", False)
    models = state.get("entry_models", [])
    three_bs = state.get("three_bs", {})
    dr = state.get("dealing_range") or {}
    zone = dr.get("zone", "")

    recommendation = "AVOID"
    reasoning = []

    # Ch 11: dependency chain - liquidity -> structure -> bias -> fractal
    if not trend:
        reasoning.append("No clear trend detected (Ch 9 bias required).")
        return {"recommendation": "AVOID", "reasoning": reasoning,
                "chapter": "Ch 9 (Bias)"}

    # Ch 10: 3 B's must align
    if not three_bs.get("all_three"):
        missing = []
        if not three_bs.get("liquidity_taken"):
            missing.append("liquidity not taken (B1)")
        if not three_bs.get("imbalance_rebalanced"):
            missing.append("imbalance not rebalanced (B2)")
        if not three_bs.get("mss_done"):
            missing.append("MSS not done (B3)")
        reasoning.append("3 B's incomplete: %s (Ch 10)." % "; ".join(missing))

        # Ch 3: IDM must be swept before entering
        if idm_active and not idm_swept:
            recommendation = "WAIT_FOR_IDM_SWEEP"
            reasoning.append("IDM active at %s; wait for the sweep (Ch 3/6)." %
                             (inr(idm_active["price"]) if idm_active else "?"))
        else:
            recommendation = "WAIT_FOR_LTF_MSS"
            reasoning.append("Waiting for LTF MSS confirmation (Ch 6).")
    else:
        # 3 B's aligned: check for an active entry model
        if models:
            best = models[0]
            model_name = best["model"]
            reasoning.append("Entry model %s triggered (Ch 6)." % model_name)

            # Ch 7: buy in discount, sell in premium (only when bias agrees)
            if trend == "up" and zone == "discount":
                recommendation = "BUY_LIMIT"
                reasoning.append("Uptrend + discount zone: buy (Ch 7).")
            elif trend == "down" and zone == "premium":
                recommendation = "SELL_LIMIT"
                reasoning.append("Downtrend + premium zone: sell (Ch 7).")
            elif trend == "up" and zone == "premium":
                recommendation = "WAIT_FOR_IDM_SWEEP"
                reasoning.append("Uptrend but in premium; wait for a discount "
                                 "retrace to the OTE (Ch 7/10).")
            elif trend == "down" and zone == "discount":
                recommendation = "WAIT_FOR_IDM_SWEEP"
                reasoning.append("Downtrend but in discount; wait for a premium "
                                 "retrace (Ch 7).")
        else:
            recommendation = "WAIT_FOR_LTF_MSS"
            reasoning.append("3 B's aligned but no entry model currently active (Ch 6).")

    # --- CRYPTO MODE ADDITIONAL GATES ---
    if market == "crypto" and recommendation in ("BUY_LIMIT",):
        if not btc_regime or btc_regime.get("available") is False or btc_regime.get("known") is False or btc_regime.get("btc_1h_trend") not in ("up", "down") or btc_regime.get("btc_15m_trend") not in ("up", "down"):
            recommendation = "WAIT_FOR_LTF_MSS"
            reasoning.append("BTC regime data is unavailable; crypto confluence cannot be established.")
        # Gate 1: BTC Macro Regime Gate
        if btc_regime and btc_regime.get("bearish"):
            recommendation = "AVOID"
            reasoning.append("BTC_MACRO_BEARISH_GATE_VETO: BTC 1H trend is %s, "
                             "15m trend is %s. All altcoin buys vetoed." % (
                                 btc_regime.get("btc_1h_trend", "?"),
                                 btc_regime.get("btc_15m_trend", "?")))

        # Gate 2: Kronos + SMC Confluence
        if recommendation == "BUY_LIMIT" and not kronos_probs:
            recommendation = "WAIT_FOR_LTF_MSS"
            reasoning.append("Kronos forecast unavailable; required crypto confluence is missing.")
        if recommendation == "BUY_LIMIT" and kronos_probs:
            prob_up = kronos_probs.get("prob_up", 0)
            p50 = kronos_probs.get("p50", 0)
            entry = current_price or 0
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (prob_up, p50, entry)) or not 0 <= prob_up <= 1 or entry <= 0 or p50 <= 0:
                recommendation = "WAIT_FOR_LTF_MSS"
                reasoning.append("Kronos forecast contains invalid probabilities or prices.")
            elif prob_up < 0.55:
                recommendation = "WAIT_FOR_LTF_MSS"
                reasoning.append("Kronos prob_up %.1f%% < 55%% threshold; "
                                 "confluence not met (Monte Carlo)." % (prob_up * 100))
            elif entry > 0 and p50 < entry * 1.006:
                recommendation = "WAIT_FOR_LTF_MSS"
                reasoning.append("Kronos p50 %s < entry*1.006 %s; "
                                 "target doesn't clear fees (Monte Carlo)." % (
                                     inr(p50), inr(entry * 1.006)))
            else:
                reasoning.append("Kronos confirms: prob_up %.1f%%, p50 %s "
                                 "(Monte Carlo confluence met)." % (
                                     prob_up * 100, inr(p50)))

    # Kronos confirmation (when available, both markets)
    if kronos_probs and recommendation in ("BUY_LIMIT", "SELL_LIMIT") and market == "equity":
        win_p = kronos_probs.get("win_prob_tp1", 0)
        hunt_p = kronos_probs.get("stop_hunt_prob", 0)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) and 0 <= v <= 1 for v in (win_p, hunt_p)):
            recommendation = "WAIT_FOR_LTF_MSS"
            reasoning.append("Kronos probabilities are invalid.")
        elif win_p < 0.40:
            recommendation = "WAIT_FOR_LTF_MSS"
            reasoning.append("Kronos win_prob_tp1 only %.1f%%; below the 40%% "
                             "threshold (Monte Carlo)." % (win_p * 100))
        elif hunt_p > 0.50:
            reasoning.append("%.1f%% of sampled paths breached the hard stop and "
                             "recovered by the candle close; recovery does not cancel "
                             "a stopped-out trade." % (hunt_p * 100))
        else:
            reasoning.append("Kronos confirms: win_prob_tp1 %.1f%%, "
                             "stop_hunt_prob %.1f%%." % (win_p * 100, hunt_p * 100))

    # Related five-minute signal-close observations are displayed separately.
    # They do not validate this caller's timeframe or OTE entry policy.

    return {"recommendation": recommendation, "reasoning": reasoning,
            "chapter": "Ch 6/7/10/11 synthesis"}


# ---------------------------------------------------------------- inspect

def check_btc_macro_regime():
    """Evaluate BTC on 1H and 15m to determine if the macro regime is bearish.
    Returns dict with btc_1h_trend, btc_15m_trend, bearish (bool)."""
    try:
        from trader_india_utils import fetch_crypto_ohlcv, get_closed_candles
        htf = fetch_crypto_ohlcv("BTC-INR", "1h", 200)
        ltf = fetch_crypto_ohlcv("BTC-INR", "15m", 200)
        if not HAS_SMC or len(htf) < 20 or len(ltf) < 20:
            return {"available": False, "known": False, "bearish": None, "btc_1h_trend": "?", "btc_15m_trend": "?"}
        closed_htf = get_closed_candles(htf, interval="1h")
        closed_ltf = get_closed_candles(ltf, interval="15m")
        if HAS_SMC:
            h_state = smc.analyze(closed_htf, market="crypto")
            l_state = smc.analyze(closed_ltf, market="crypto")
            h_trend = h_state["structure"]["trend"]
            l_trend = l_state["structure"]["trend"]
            bearish = (h_trend == "down" and l_trend == "down")
            known = h_trend in ("up", "down") and l_trend in ("up", "down")
            return {"available": known, "known": known, "bearish": bearish if known else None,
                    "btc_1h_trend": h_trend, "btc_15m_trend": l_trend}
    except Exception:
        pass
    return {"available": False, "known": False, "bearish": None, "btc_1h_trend": "?", "btc_15m_trend": "?"}


def inspect(symbol, budget=None, use_kronos=True, interval="5m", market="equity"):
    """The full unified intelligence packet for one symbol.
    market == 'equity': the existing NSE pipeline.
    market == 'crypto': skips equity-only skills, applies BTC gate and
    Kronos+SMC confluence."""
    if budget is not None and (not math.isfinite(budget) or budget <= 0):
        raise BrainError("budget must be positive and finite")
    if market not in ("equity", "crypto"):
        raise BrainError("market must be equity or crypto")
    symbol = symbol.upper().replace(".NS", "")
    if market == "crypto":
        symbol = symbol.upper()
    result = {"symbol": symbol,
              "market": market,
              "timestamp": _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=5, minutes=30))).replace(microsecond=0).isoformat()}

    # 1. Fetch candles
    try:
        if market == "crypto":
            from trader_india_utils import fetch_crypto_ohlcv, get_closed_candles
            raw_candles = fetch_crypto_ohlcv(symbol, interval, 500)
            closed_candles = get_closed_candles(raw_candles, interval=interval)
            candles = closed_candles
        else:
            candles = fetch_candles(symbol, interval=interval)
    except Exception as exc:
        raise BrainError("could not fetch data for %s: %s" % (symbol, exc))
    result["candle_count"] = len(candles)
    result["last_price"] = candles[-1]["close"] if candles else None
    result["data_timestamp"] = str(candles[-1].get("timestamp")) if candles else None
    result["timeframe"] = interval

    # 2. SMC Playbook analysis (trader-smc)
    smc_state = None
    if HAS_SMC and len(candles) >= 10:
        try:
            smc_state = smc.analyze(candles, market=market)
        except smc.SMCEngineError as exc:
            raise BrainError("Invalid analysis data: %s" % exc) from exc
        result["structure"] = {
            "trend": smc_state["structure"]["trend"],
            "idm_active": smc_state["structure"]["idm_active"],
            "idm_swept": smc_state["structure"]["idm_swept"],
        }
        result["three_bs"] = smc_state.get("three_bs")
        result["killzone"] = smc_state.get("killzone")
        result["dealing_range"] = smc_state.get("dealing_range")
        result["entry_models"] = smc_state.get("entry_models")
        result["blocks"] = len(smc_state.get("blocks", []))
        result["fvgs"] = len([f for f in smc_state.get("fvgs", [])
                              if not f.get("mitigated")])

    # 3. Kronos forecast (trader-kronos)
    kronos_probs = None
    if use_kronos and HAS_KRONOS and smc_state:
        dr = smc_state.get("dealing_range") or {}
        if dr and candles:
            try:
                entry, sl, tp1, tp2 = _execution_levels(smc_state, candles[-1]["close"])
                direction = "buy" if smc_state["structure"]["trend"] == "up" else "sell"
                compute_rr(entry, sl, tp1, tp2, direction, market=market)
                pred = kronos.KronosExtendedPredictor()
                minutes = interval_seconds(interval) // 60
                if market == "crypto":
                    kronos_probs = pred.forecast_cached(_to_df(candles), candles[-1]["timestamp"],
                        symbol=symbol, timeframe=interval, freq_minutes=minutes, market=market)
                else:
                    fc = pred.forecast_with_levels(
                        _to_df(candles), candles[-1]["timestamp"], entry, tp1, tp2, sl,
                        direction, pred_len=24, num_samples=30, freq_minutes=minutes, market=market)
                    kronos_probs = fc.get("probabilities")
                result["kronos"] = kronos_probs
                result["kronos_direction"] = direction
            except Exception as exc:
                result["kronos_error"] = str(exc)

    # 4. Institutional footprint (skip equity-only skills in crypto mode)
    if market == "crypto":
        result["institutional"] = {"symbol": symbol, "available": False, "sources": [],
            "reason": "Indian equity disclosure feeds do not cover crypto."}
        btc_regime = check_btc_macro_regime()
        result["btc_regime"] = btc_regime
    else:
        result["institutional"] = get_institutional_footprint(symbol)
        btc_regime = None

    # 5. Self-test track record (trader-orchestrator)
    models = smc_state.get("entry_models", []) if smc_state else []
    result["self_test"] = get_self_test_record(symbol, model=models[0]["model"] if models else None)

    # 6. The decision
    decision = decide(smc_state, kronos_probs, result.get("self_test"),
                      result.get("last_price"), market=market,
                      btc_regime=btc_regime)
    result["decision"] = decision

    # 7. Execution blueprint (exact prices)
    if smc_state and decision["recommendation"] in ("BUY_LIMIT", "SELL_LIMIT"):
        trend = smc_state["structure"]["trend"]
        entry = candles[-1]["close"]
        best_entry, sl, tp1, tp2 = _execution_levels(smc_state, entry)
        entry_refinement = "OTE 0.705" if best_entry != entry else "latest close"

        try:
            rr = compute_rr(best_entry, sl, tp1, tp2, trend, market=market)
        except BrainError as exc:
            result["decision"] = {"recommendation": "AVOID", "reasoning": [str(exc)]}
            return result

        if rr["rr_tp1"] <= 0 or rr["rr_tp2"] <= 0:
            result["decision"] = {"recommendation": "AVOID", "reasoning": [
                "Estimated transaction costs consume the target reward; no executable proposal is justified."]}
            result["candidate_rr"] = rr
            return result

        # Integer share sizing (trader-budget logic)
        qty = 0
        if budget and market == "equity":
            qty = int(budget / (best_entry + rr["estimated_friction_inr"]))

        result["execution"] = {
            "action": decision["recommendation"],
            "entry_price": round(best_entry, 2),
            "entry_refinement": entry_refinement,
            "hard_sl": round(sl, 2),
            "tp1": round(tp1, 2),
            "tp2": round(tp2, 2),
            "rr": rr,
            "quantity": qty if budget and market == "equity" else None,
            "budget": budget,
        }

        # Trailing ITH/ITL stop (Ch 8: first line of defence)
        ith_itl = smc_state.get("ith_itl") or {}
        if trend == "up" and ith_itl.get("itl"):
            result["execution"]["trailing_stop"] = round(ith_itl["itl"][-1]["price"], 2)
        elif trend == "down" and ith_itl.get("ith"):
            result["execution"]["trailing_stop"] = round(ith_itl["ith"][-1]["price"], 2)

        # Broker payload (ready for /trader-broker)
        side = "buy" if trend == "up" else "sell"
        if market != "equity" or to_yf_ticker(symbol).startswith(("^", "%5E")) or qty <= 0 or side == "sell":
            result["execution"]["order_status"] = "analysis only; requires instrument, holdings, budget and risk validation"
            return result
        result["broker_payload"] = {
            "symbol": symbol, "exchange": "NSE",
            "side": side, "qty": str(qty) if qty else "0",
            "product": "CNC", "type": "limit",
            "limit_price": str(round(best_entry, 2)),
            "time_in_force": "day",
        }

    return result


def _to_df(candles):
    try:
        import pandas as pd
        return pd.DataFrame(candles)
    except ImportError:
        return candles


# ---------------------------------------------------------------- rendering

def render_inspect(result):
    """Human-readable report from an inspect() result."""
    lines = []
    lines.append("=" * 60)
    lines.append("UNIFIED INTELLIGENCE PACKET: %s" % result["symbol"])
    lines.append("Timestamp: %s" % result["timestamp"])
    lines.append("Data: %s | interval %s" % (result.get("data_timestamp", "unknown"), result.get("timeframe", "unknown")))
    lines.append("Last price: %s" % inr(result["last_price"]) if result.get("last_price") else "n/a")
    lines.append("=" * 60)

    if result.get("structure"):
        lines.append("\n--- STRUCTURE (Ch 3/9) ---")
        lines.append("Trend: %s" % result["structure"]["trend"])
        idm = result["structure"].get("idm_active")
        if idm:
            lines.append("IDM: %s at %s" % (
                "SWEPT" if result["structure"]["idm_swept"] else "active",
                inr(idm["price"])))

    if result.get("three_bs"):
        lines.append("\n--- 3 B's CHECKLIST (Ch 10) ---")
        for k, v in result["three_bs"].items():
            lines.append("  %s: %s" % (k, v))

    if result.get("dealing_range"):
        dr = result["dealing_range"]
        lines.append("\n--- DEALING RANGE (Ch 9) ---")
        lines.append("High: %s | Low: %s | Eq: %s" % (
            inr(dr["high"]), inr(dr["low"]), inr(dr["equilibrium"])))
        lines.append("Position: %.1f%% (%s)" % (
            dr["current_position"] * 100, dr["zone"]))

    if result.get("killzone"):
        lines.append("\nKillzone: %s" % result["killzone"])

    if result.get("kronos"):
        lines.append("\n--- KRONOS-2K FORECAST ---")
        for k, v in sorted(result["kronos"].items()):
            lines.append("  %s: %s" % (k, v))

    if result.get("kronos_error"):
        lines.append("\nKronos unavailable: %s" % result["kronos_error"])
    if result.get("institutional", {}).get("reason"):
        lines.append("\nInstitutional coverage: %s" % result["institutional"]["reason"])
    if result.get("self_test"):
        st = result["self_test"]
        lines.append("\n--- RELATED FIVE-MINUTE PAPER HISTORY ---")
        if st.get("available"):
            lines.append("  Trades: %d | Closed: %d | Win rate: %.1f%%" % (
                st["trades"], st["closed"], st["win_rate"] * 100))
            lines.append("  Signal-close entries; this history does not validate the current OTE proposal.")
        else:
            lines.append("  No self-test data yet (run /trader-orchestrator).")

    if result.get("decision"):
        lines.append("\n" + "=" * 60)
        lines.append("--- DECISION: %s ---" % result["decision"]["recommendation"])
        lines.append("=" * 60)
        for r in result["decision"]["reasoning"]:
            lines.append("  %s" % r)

    if result.get("execution"):
        ex = result["execution"]
        lines.append("\n--- EXECUTION BLUEPRINT ---")
        lines.append("  Action: %s" % ex["action"])
        lines.append("  Entry: %s (%s)" % (inr(ex["entry_price"]), ex["entry_refinement"]))
        lines.append("  Hard SL: %s" % inr(ex["hard_sl"]))
        lines.append("  TP1: %s (RR %s)" % (inr(ex["tp1"]), ex["rr"]["rr_tp1"]))
        lines.append("  TP2: %s (RR %s)" % (inr(ex["tp2"]), ex["rr"]["rr_tp2"]))
        if ex.get("trailing_stop"):
            lines.append("  Trailing ITH/ITL stop: %s" % inr(ex["trailing_stop"]))
        if ex.get("quantity"):
            lines.append("  Quantity: %d whole shares" % ex["quantity"])

    lines.append("\n" + "=" * 60)
    lines.append("Education and analysis tooling, not financial advice.")
    lines.append("No order is placed until /trader-risk passes and you say yes.")
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Unified Intelligence Packet "
                                             "(trader-brain). Not financial advice.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("inspect", help="Full analysis and recommendation for a symbol")
    p.add_argument("symbol", help="NSE symbol or crypto pair (e.g. RELIANCE or BTC-INR)")
    p.add_argument("--budget", type=float, help="position budget in INR")
    p.add_argument("--interval", default="5m")
    p.add_argument("--market", default="equity", choices=["equity", "crypto"],
                   help="market mode: equity (NSE default) or crypto (24/7)")
    p.add_argument("--no-kronos", action="store_true")

    p = sub.add_parser("selftest", help="Show the self-test performance record")
    p.add_argument("--symbol", help="filter by symbol")

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 1

    if args.cmd == "inspect":
        try:
            result = inspect(args.symbol, budget=args.budget,
                             use_kronos=not args.no_kronos,
                             interval=args.interval,
                             market=args.market)
        except BrainError as exc:
            print("brain: %s" % exc, file=sys.stderr)
            return 2
        print(render_inspect(result))
        return 0

    if args.cmd == "selftest":
        if not HAS_TESTER:
            print("brain: trader-orchestrator not available", file=sys.stderr)
            return 2
        print(tester.render_summary(symbol=args.symbol))
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
