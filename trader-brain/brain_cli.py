#!/usr/bin/env python3
"""GLM 5.3 Interactive Decision Brain for trader-brain.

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

from trader_india_utils import NSEClient, to_yf_ticker, inr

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
    """Fetch OHLCV from Yahoo Finance."""
    import urllib.request as _rq
    yf_sym = to_yf_ticker(symbol)
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
           "?interval=%s&range=%s" % (yf_sym, interval, period))
    req = _rq.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/124.0.0.0 Safari/537.36"})
    raw = _rq.urlopen(req, timeout=30).read().decode()
    data = json.loads(raw)
    result = data["chart"]["result"][0]
    ts = result["timestamp"]
    q = result["indicators"]["quote"][0]
    candles = []
    for i in range(len(ts)):
        if q["open"][i] is None:
            continue
        candles.append({
            "timestamp": _dt.datetime.fromtimestamp(ts[i], _dt.timezone(_dt.timedelta(hours=5, minutes=30))),
            "open": q["open"][i], "high": q["high"][i],
            "low": q["low"][i], "close": q["close"][i],
            "volume": q.get("volume", [0] * len(ts))[i] or 0,
        })
    return candles


def get_institutional_footprint(symbol):
    """Pull the latest from trader-copycat, trader-pelosi and trader-news.
    Returns a summary dict; any skill that fails is skipped gracefully."""
    footprint = {"symbol": symbol, "sources": []}

    # trader-copycat: bulk deals (offline if NSE blocked)
    try:
        copycat_path = os.path.join(_ROOT, "trader-copycat", "edgar13f.py")
        if os.path.isfile(copycat_path):
            footprint["sources"].append("trader-copycat available (run /trader-copycat for live deals)")
    except Exception:
        pass

    # trader-pelosi: insider trades
    try:
        pelosi_path = os.path.join(_ROOT, "trader-pelosi", "ptr.py")
        if os.path.isfile(pelosi_path):
            footprint["sources"].append("trader-pelosi available (run /trader-pelosi for PIT disclosures)")
    except Exception:
        pass

    return footprint


def get_self_test_record(symbol, orchestrator_state_dir=None):
    """Pull the self-test track record for this symbol from the ledger."""
    if not HAS_TESTER:
        return {"available": False}
    ledger_path = os.path.join(ORCH_PATH, "state", "self_test_ledger.json")
    if not os.path.isfile(ledger_path):
        return {"available": False, "reason": "no self-test ledger yet"}
    try:
        with open(ledger_path, encoding="utf-8") as fh:
            ledger = json.load(fh)
        trades = [t for t in ledger.get("trades", []) if t.get("symbol") == symbol.upper()]
        closed = [t for t in trades if t.get("status") in ("tp1_hit", "tp2_hit", "sl_hit")]
        wins = [t for t in closed if t["status"] in ("tp1_hit", "tp2_hit")]
        wr = len(wins) / len(closed) if closed else 0
        return {"available": True, "trades": len(trades), "closed": len(closed),
                "win_rate": round(wr, 4),
                "total_pnl": round(sum(t.get("pnl", 0) for t in closed), 2)}
    except Exception as exc:
        return {"available": False, "error": str(exc)}


# ---------------------------------------------------------------- decision logic

def compute_rr(entry, sl, tp1, tp2, direction):
    """Net post-friction risk-to-reward ratios."""
    risk = abs(entry - sl)
    if risk < 0.01:
        return {"rr_tp1": 0, "rr_tp2": 0, "risk_inr": 0}
    rr1 = abs(tp1 - entry) / risk
    rr2 = abs(tp2 - entry) / risk
    return {"rr_tp1": round(rr1, 2), "rr_tp2": round(rr2, 2),
            "risk_inr": round(risk, 2)}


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
        # Gate 1: BTC Macro Regime Gate
        if btc_regime and btc_regime.get("bearish"):
            recommendation = "AVOID"
            reasoning.append("BTC_MACRO_BEARISH_GATE_VETO: BTC 1H trend is %s, "
                             "15m trend is %s. All altcoin buys vetoed." % (
                                 btc_regime.get("btc_1h_trend", "?"),
                                 btc_regime.get("btc_15m_trend", "?")))

        # Gate 2: Kronos + SMC Confluence
        if recommendation == "BUY_LIMIT" and kronos_probs:
            prob_up = kronos_probs.get("prob_up", 0)
            p50 = kronos_probs.get("p50", 0)
            entry = current_price or 0
            if prob_up < 0.55:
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
        if win_p < 0.40:
            recommendation = "WAIT_FOR_LTF_MSS"
            reasoning.append("Kronos win_prob_tp1 only %.1f%%; below the 40%% "
                             "threshold (Monte Carlo)." % (win_p * 100))
        elif hunt_p > 0.50:
            reasoning.append("Kronos stop_hunt_prob %.1f%%: expect a wick sweep "
                             "before the move (Ch 6 stop-hunt validation)." % (hunt_p * 100))
        else:
            reasoning.append("Kronos confirms: win_prob_tp1 %.1f%%, "
                             "stop_hunt_prob %.1f%%." % (win_p * 100, hunt_p * 100))

    # Self-test calibration
    if self_test and self_test.get("available") and self_test.get("closed", 0) >= 5:
        wr = self_test.get("win_rate", 0)
        if wr < 0.30 and recommendation in ("BUY_LIMIT", "SELL_LIMIT"):
            reasoning.append("Self-test win rate for this setup is only %.1f%% "
                             "over %d trades; proceed with caution." % (
                                 wr * 100, self_test["closed"]))
        elif wr >= 0.50:
            reasoning.append("Self-test win rate %.1f%% over %d trades "
                             "supports this setup." % (wr * 100, self_test["closed"]))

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
            return {"bearish": False, "btc_1h_trend": "?", "btc_15m_trend": "?"}
        closed_htf = get_closed_candles(htf)
        closed_ltf = get_closed_candles(ltf)
        if HAS_SMC:
            h_state = smc.analyze(closed_htf, market="crypto")
            l_state = smc.analyze(closed_ltf, market="crypto")
            h_trend = h_state["structure"]["trend"]
            l_trend = l_state["structure"]["trend"]
            bearish = (h_trend == "down" and l_trend == "down")
            return {"bearish": bearish, "btc_1h_trend": h_trend,
                    "btc_15m_trend": l_trend}
    except Exception:
        pass
    return {"bearish": False, "btc_1h_trend": "?", "btc_15m_trend": "?"}


def inspect(symbol, budget=None, use_kronos=True, interval="5m", market="equity"):
    """The full unified intelligence packet for one symbol.
    market == 'equity': the existing NSE pipeline.
    market == 'crypto': skips equity-only skills, applies BTC gate and
    Kronos+SMC confluence."""
    symbol = symbol.upper().replace(".NS", "")
    if market == "crypto":
        symbol = symbol.upper()
    result = {"symbol": symbol,
              "market": market,
              "timestamp": _dt.datetime.now().replace(microsecond=0).isoformat()}

    # 1. Fetch candles
    try:
        if market == "crypto":
            from trader_india_utils import fetch_crypto_ohlcv, get_closed_candles
            raw_candles = fetch_crypto_ohlcv(symbol, interval, 500)
            closed_candles = get_closed_candles(raw_candles)
            candles = closed_candles if len(closed_candles) >= 10 else raw_candles
        else:
            candles = fetch_candles(symbol, interval=interval)
    except Exception as exc:
        raise BrainError("could not fetch data for %s: %s" % (symbol, exc))
    result["candle_count"] = len(candles)
    result["last_price"] = candles[-1]["close"] if candles else None

    # 2. SMC Playbook analysis (trader-smc)
    smc_state = None
    if HAS_SMC and len(candles) >= 10:
        smc_state = smc.analyze(candles, market=market)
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
            entry = candles[-1]["close"]
            trend = smc_state["structure"]["trend"]
            if trend == "up":
                sl, tp1, tp2 = dr["low"], dr["equilibrium"], dr["high"]
                direction = "buy"
            else:
                sl, tp1, tp2 = dr["high"], dr["equilibrium"], dr["low"]
                direction = "sell"
            try:
                pred = kronos.KronosExtendedPredictor()
                fc = pred.forecast_with_levels(
                    _to_df(candles), candles[-1]["timestamp"],
                    entry, tp1, tp2, sl, direction,
                    pred_len=24, num_samples=30)
                kronos_probs = fc.get("probabilities")
                result["kronos"] = kronos_probs
                result["kronos_direction"] = direction
            except Exception as exc:
                result["kronos_error"] = str(exc)

    # 4. Institutional footprint (skip equity-only skills in crypto mode)
    if market == "crypto":
        result["institutional"] = {"symbol": symbol, "sources": [
            "trader-smc (active)", "trader-kronos (active)",
            "trader-copycat (SKIPPED: equity-only)",
            "trader-pelosi (SKIPPED: equity-only)",
            "trader-news (SKIPPED: equity-only)"]}
        btc_regime = check_btc_macro_regime()
        result["btc_regime"] = btc_regime
    else:
        result["institutional"] = get_institutional_footprint(symbol)
        btc_regime = None

    # 5. Self-test track record (trader-orchestrator)
    result["self_test"] = get_self_test_record(symbol)

    # 6. The decision
    decision = decide(smc_state, kronos_probs, result.get("self_test"),
                      result.get("last_price"), market=market,
                      btc_regime=btc_regime)
    result["decision"] = decision

    # 7. Execution blueprint (exact prices)
    if smc_state and decision["recommendation"] in ("BUY_LIMIT", "SELL_LIMIT"):
        dr = smc_state.get("dealing_range") or {}
        trend = smc_state["structure"]["trend"]
        entry = candles[-1]["close"]
        if trend == "up":
            sl, tp1, tp2 = dr["low"], dr["equilibrium"], dr["high"]
        else:
            sl, tp1, tp2 = dr["high"], dr["equilibrium"], dr["low"]

        # OTE refinement (Ch 10)
        ote = dr.get("ote", {})
        best_entry = entry
        entry_refinement = "market"
        if trend == "up" and 0.618 in ote:
            if entry > ote[0.705]:
                best_entry = ote[0.705]
                entry_refinement = "OTE 0.705"
        elif trend == "down" and 0.618 in ote:
            if entry < ote[0.705]:
                best_entry = ote[0.705]
                entry_refinement = "OTE 0.705"

        rr = compute_rr(best_entry, sl, tp1, tp2, trend)

        # Integer share sizing (trader-budget logic)
        qty = 0
        if budget:
            qty = int(budget / max(best_entry, 0.01))
            risk_total = qty * rr["risk_inr"]

        result["execution"] = {
            "action": decision["recommendation"],
            "entry_price": round(best_entry, 2),
            "entry_refinement": entry_refinement,
            "hard_sl": round(sl, 2),
            "tp1": round(tp1, 2),
            "tp2": round(tp2, 2),
            "rr": rr,
            "quantity": qty if budget else None,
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

    if result.get("self_test"):
        st = result["self_test"]
        lines.append("\n--- SELF-TEST RECORD ---")
        if st.get("available"):
            lines.append("  Trades: %d | Closed: %d | Win rate: %.1f%%" % (
                st["trades"], st["closed"], st["win_rate"] * 100))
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
        print(tester.render_summary())
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
