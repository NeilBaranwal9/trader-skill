#!/usr/bin/env python3
"""Live self-testing and auto-calibration engine for trader-orchestrator.

Runs on live NSE market data (09:15-15:30 IST). Whenever the SMC engine
detects a Playbook entry model (M1-M5), it runs the Kronos-2K forecaster
and logs a virtual shadow trade. On every subsequent candle close it grades
the open shadow trades against real market High/Low to compute MFE, MAE,
TP1/TP2/SL hits, and Kronos trajectory error, then updates
calibration_weights.json per symbol and per entry model.

Standard library plus numpy. The Kronos model requires torch (skipped
gracefully when unavailable).
"""

import datetime as _dt
import json
import math
import os
import sys
import time

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_ROOT = os.path.dirname(_HERE)

from trader_india_utils import NSEClient, to_yf_ticker

SMC_PATH = os.path.join(_ROOT, "trader-smc")
KRONOS_PATH = os.path.join(_ROOT, "trader-kronos")

for p in (SMC_PATH, KRONOS_PATH):
    if os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)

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

STATE_DIR = os.path.join(_HERE, "state")
LEDGER_PATH = os.path.join(STATE_DIR, "self_test_ledger.json")
CALIBRATION_PATH = os.path.join(STATE_DIR, "calibration_weights.json")
FRICTION_STT = 0.001
FRICTION_EXCHANGE = 0.0000297
FRICTION_STAMP = 0.00015
FRICTION_GST = 0.18


class SelfTesterError(Exception):
    pass


def load_json(path, default=None):
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return default if default is not None else {}


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")


def round_trip_friction(value_inr):
    sell = value_inr * (FRICTION_STT + FRICTION_EXCHANGE)
    buy = value_inr * (FRICTION_STT + FRICTION_EXCHANGE + FRICTION_STAMP)
    gst = FRICTION_GST * 2 * value_inr * FRICTION_EXCHANGE
    return round(sell + buy + gst, 2)


def fetch_live_candles(symbol, interval="5m", period="1d"):
    """Fetch the latest OHLCV candles from Yahoo Finance."""
    import gzip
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


def is_market_hours():
    now = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=5, minutes=30)))
    if now.weekday() >= 5:
        return False
    t = (now.hour, now.minute)
    return (9, 15) <= t <= (15, 30)


def detect_and_log_shadow_trade(symbol, candles, kronos_predictor=None):
    """Run the SMC engine, and if an entry model triggers, run Kronos and
    log a shadow trade into the ledger."""
    if not HAS_SMC:
        raise SelfTesterError("smc_engine module not available")

    state = smc.analyze(candles)
    models = state.get("entry_models", [])
    if not models:
        return None

    model = models[0]
    entry_price = candles[-1]["close"]

    # Determine direction from the model and trend
    trend = state["structure"]["trend"]
    direction = "buy" if trend == "up" else "sell"
    if model["model"] == "M5_CHOCH_SWEEP":
        direction = "buy" if trend == "up" else "sell"

    # Compute SL, TP1, TP2 from the structure
    dr = state.get("dealing_range") or {}
    if not dr:
        return None
    if direction == "buy":
        sl = dr["low"]
        tp1 = dr["equilibrium"]
        tp2 = dr["high"]
    else:
        sl = dr["high"]
        tp1 = dr["equilibrium"]
        tp2 = dr["low"]

    # Run Kronos if available
    kronos_probs = None
    kronos_forecast = None
    if kronos_predictor and HAS_KRONOS:
        try:
            fc = kronos_predictor.forecast_with_levels(
                _candles_to_df(candles), candles[-1]["timestamp"],
                entry_price, tp1, tp2, sl, direction,
                pred_len=24, num_samples=30)
            kronos_probs = fc.get("probabilities")
            kronos_forecast = fc.get("mean_trajectory")
        except Exception:
            pass

    friction = round_trip_friction(entry_price)

    trade = {
        "id": "%s_%s_%s" % (symbol, model["model"],
                            candles[-1]["timestamp"].strftime("%Y%m%d_%H%M")),
        "symbol": symbol,
        "model": model["model"],
        "direction": direction,
        "entry_time": candles[-1]["timestamp"].isoformat(),
        "entry_price": entry_price,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "status": "open",
        "mfe": 0.0,
        "mae": 0.0,
        "friction_inr": friction,
        "trend": trend,
        "three_bs": state.get("three_bs", {}),
        "killzone": state.get("killzone"),
        "kronos_probabilities": kronos_probs,
        "kronos_forecast": (kronos_forecast[-6:, 3].round(2).tolist()
                            if kronos_forecast is not None else None),
    }

    ledger = load_json(LEDGER_PATH, {"trades": []})
    ledger["trades"].append(trade)
    save_json(LEDGER_PATH, ledger)
    return trade


def _candles_to_df(candles):
    """Convert candle dicts to a minimal DataFrame-like object that Kronos
    can consume (or a dict of arrays when pandas is absent)."""
    try:
        import pandas as pd
        return pd.DataFrame(candles)
    except ImportError:
        return candles


def grade_open_trades(candles):
    """Check all open shadow trades against the latest market data.
    Record MFE/MAE and whether TP1, TP2 or SL was hit."""
    ledger = load_json(LEDGER_PATH, {"trades": []})
    trades = ledger.get("trades", [])
    updated = False

    if not candles:
        return ledger

    for trade in trades:
        if trade["status"] != "open":
            continue
        symbol = trade["symbol"]
        entry_time = trade["entry_time"]
        entry_price = trade["entry_price"]
        direction = trade["direction"]

        # Find candles after entry
        for c in candles:
            if c["timestamp"].isoformat() <= entry_time:
                continue
            updated = True

            if direction == "buy":
                fav = c["high"] - entry_price
                adv = entry_price - c["low"]
                trade["mfe"] = max(trade["mfe"], round(fav, 2))
                trade["mae"] = max(trade["mae"], round(adv, 2))
                if c["low"] <= trade["sl"]:
                    trade["status"] = "sl_hit"
                    trade["exit_price"] = trade["sl"]
                    trade["pnl"] = round(trade["sl"] - entry_price - trade["friction_inr"], 2)
                    break
                if c["high"] >= trade["tp2"]:
                    trade["status"] = "tp2_hit"
                    trade["exit_price"] = trade["tp2"]
                    trade["pnl"] = round(trade["tp2"] - entry_price - trade["friction_inr"], 2)
                    break
                if c["high"] >= trade["tp1"] and trade.get("status") == "open":
                    trade["status"] = "tp1_hit"
                    trade["exit_price"] = trade["tp1"]
                    trade["pnl"] = round(trade["tp1"] - entry_price - trade["friction_inr"], 2)
            else:
                fav = entry_price - c["low"]
                adv = c["high"] - entry_price
                trade["mfe"] = max(trade["mfe"], round(fav, 2))
                trade["mae"] = max(trade["mae"], round(adv, 2))
                if c["high"] >= trade["sl"]:
                    trade["status"] = "sl_hit"
                    trade["exit_price"] = trade["sl"]
                    trade["pnl"] = round(entry_price - trade["sl"] - trade["friction_inr"], 2)
                    break
                if c["low"] <= trade["tp2"]:
                    trade["status"] = "tp2_hit"
                    trade["exit_price"] = trade["tp2"]
                    trade["pnl"] = round(entry_price - trade["tp2"] - trade["friction_inr"], 2)
                    break
                if c["low"] <= trade["tp1"] and trade.get("status") == "open":
                    trade["status"] = "tp1_hit"
                    trade["exit_price"] = trade["tp1"]
                    trade["pnl"] = round(entry_price - trade["tp1"] - trade["friction_inr"], 2)

    if updated:
        save_json(LEDGER_PATH, ledger)
    return ledger


def update_calibration(ledger):
    """Compute per-model and per-symbol win rates and update
    calibration_weights.json."""
    trades = ledger.get("trades", [])
    closed = [t for t in trades if t["status"] in ("tp1_hit", "tp2_hit", "sl_hit")]

    by_model = {}
    by_symbol = {}
    for t in closed:
        for key, bag in (("model", by_model), ("symbol", by_symbol)):
            k = t[key]
            if k not in bag:
                bag[k] = {"wins": 0, "losses": 0, "total_pnl": 0.0}
            if t["status"] in ("tp1_hit", "tp2_hit"):
                bag[k]["wins"] += 1
            else:
                bag[k]["losses"] += 1
            bag[k]["total_pnl"] += t.get("pnl", 0)

    cal = {}
    for name, bag in list(by_model.items()) + list(by_symbol.items()):
        total = bag["wins"] + bag["losses"]
        cal[name] = {
            "trades": total,
            "win_rate": round(bag["wins"] / total, 4) if total else 0,
            "total_pnl": round(bag["total_pnl"], 2),
        }

    result = {
        "updated_at": _dt.datetime.now().replace(microsecond=0).isoformat(),
        "total_trades": len(trades),
        "closed_trades": len(closed),
        "by_model": {k: v for k, v in by_model.items()},
        "by_symbol": {k: v for k, v in by_symbol.items()},
        "calibration": cal,
    }
    save_json(CALIBRATION_PATH, result)
    return result


def run_once(symbols, use_kronos=True):
    """One full self-test cycle: fetch data, detect setups, log shadow trades,
    grade open trades, update calibration. Returns a summary dict."""
    kronos_pred = None
    if use_kronos and HAS_KRONOS:
        try:
            kronos_pred = kronos.KronosExtendedPredictor()
        except Exception:
            kronos_pred = None

    results = {"timestamp": _dt.datetime.now().replace(microsecond=0).isoformat(),
               "market_open": is_market_hours(),
               "symbols": {}, "new_trades": [], "graded": 0}

    for sym in symbols:
        try:
            candles = fetch_live_candles(sym)
        except Exception as exc:
            results["symbols"][sym] = {"error": str(exc)}
            continue

        # Grade existing open trades
        ledger_before = load_json(LEDGER_PATH, {"trades": []})
        open_before = sum(1 for t in ledger_before["trades"] if t["status"] == "open")
        grade_open_trades(candles)
        ledger_after = load_json(LEDGER_PATH, {"trades": []})
        open_after = sum(1 for t in ledger_after["trades"] if t["status"] == "open")
        graded = open_before - open_after
        results["graded"] += graded

        # Detect new setups
        trade = detect_and_log_shadow_trade(sym, candles, kronos_pred)
        if trade:
            results["new_trades"].append({
                "symbol": sym, "model": trade["model"],
                "direction": trade["direction"],
                "entry": trade["entry_price"]})

        results["symbols"][sym] = {
            "candles": len(candles),
            "price": candles[-1]["close"] if candles else None,
        }

    # Update calibration
    ledger = load_json(LEDGER_PATH, {"trades": []})
    cal = update_calibration(ledger)
    results["calibration_updated"] = True
    return results


def run_loop(symbols, interval_seconds=300, max_iterations=None):
    """Run the self-test in a loop (every 5 minutes by default) during
    NSE market hours. Stops after max_iterations or when market closes."""
    iteration = 0
    while True:
        if not is_market_hours():
            print("Market closed. Exiting.")
            break
        result = run_once(symbols)
        new = len(result["new_trades"])
        print("[%s] iter %d: %d symbols, %d new trades, %d graded" % (
            result["timestamp"], iteration + 1, len(result["symbols"]),
            new, result["graded"]))
        iteration += 1
        if max_iterations and iteration >= max_iterations:
            break
        time.sleep(interval_seconds)


def render_summary():
    """Print a summary of the self-test performance."""
    ledger = load_json(LEDGER_PATH, {"trades": []})
    cal = load_json(CALIBRATION_PATH, {})

    lines = ["=== SELF-TEST SUMMARY ==="]
    lines.append("Total shadow trades: %d" % len(ledger.get("trades", [])))
    closed = [t for t in ledger.get("trades", [])
              if t["status"] in ("tp1_hit", "tp2_hit", "sl_hit")]
    lines.append("Closed trades: %d" % len(closed))

    wins = [t for t in closed if t["status"] in ("tp1_hit", "tp2_hit")]
    losses = [t for t in closed if t["status"] == "sl_hit"]
    total = len(closed)
    wr = len(wins) / total if total else 0
    lines.append("Win rate: %.1f%% (%d wins / %d losses)" % (
        wr * 100, len(wins), len(losses)))

    total_pnl = sum(t.get("pnl", 0) for t in closed)
    lines.append("Net P&L (after friction): %s%.2f" % (
        "+" if total_pnl >= 0 else "", total_pnl))

    if cal.get("calibration"):
        lines.append("\nPer-model calibration:")
        for name, data in sorted(cal["calibration"].items()):
            lines.append("  %s: %d trades, %.1f%% win rate, PnL %.2f" % (
                name, data["trades"],
                data["win_rate"] * 100 if data["win_rate"] else 0,
                data["total_pnl"]))

    lines.append("\nEducation and tooling, not financial advice.")
    return "\n".join(lines)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Live self-tester and auto-calibrator "
                                             "(trader-orchestrator).")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("run", help="Run one self-test cycle")
    p.add_argument("symbols", nargs="+", help="NSE symbols to watch")
    p.add_argument("--no-kronos", action="store_true",
                   help="skip Kronos (faster, SMC only)")

    p = sub.add_parser("loop", help="Run continuously during market hours")
    p.add_argument("symbols", nargs="+")
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--max-iterations", type=int)

    p = sub.add_parser("summary", help="Show the self-test performance summary")

    p = sub.add_parser("reset", help="Clear the ledger and calibration")

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 1

    if args.cmd == "run":
        result = run_once(args.symbols, use_kronos=not args.no_kronos)
        print(json.dumps(result, indent=2, default=str))
        return 0

    if args.cmd == "loop":
        run_loop(args.symbols, args.interval, args.max_iterations)
        return 0

    if args.cmd == "summary":
        print(render_summary())
        return 0

    if args.cmd == "reset":
        save_json(LEDGER_PATH, {"trades": []})
        save_json(CALIBRATION_PATH, {})
        print("Self-test ledger and calibration cleared.")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
