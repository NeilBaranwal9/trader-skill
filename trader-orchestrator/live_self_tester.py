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
import tempfile
from contextlib import contextmanager
from functools import wraps

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_ROOT = os.path.dirname(_HERE)

from trader_india_utils import NSEClient, to_yf_ticker, get_closed_candles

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

_PREDICTOR = None

STATE_DIR = os.environ.get("TRADER_STATE_DIR", os.path.join("trader", "state"))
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
            data = json.load(fh)
            if not isinstance(data, dict):
                raise SelfTesterError("Expected a JSON object in %s; state was not changed" % path)
            if os.path.abspath(path) == os.path.abspath(LEDGER_PATH):
                if not isinstance(data.get("trades"), list) or any(not isinstance(t, dict) for t in data["trades"]):
                    raise SelfTesterError("Ledger needs a trades list containing trade objects; state was not changed: %s" % path)
            return data
    return default if default is not None else {}


def save_json(path, data):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".trader-", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, allow_nan=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _ledger_transaction(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        lock_path = LEDGER_PATH + ".lock"
        os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise SelfTesterError("Another ledger writer is active; if a prior process crashed, inspect and remove %s" % lock_path) from exc
        try:
            os.close(fd)
            return fn(*args, **kwargs)
        finally:
            os.unlink(lock_path)
    return wrapped

def round_trip_friction(value_inr):
    sell = value_inr * (FRICTION_STT + FRICTION_EXCHANGE)
    buy = value_inr * (FRICTION_STT + FRICTION_EXCHANGE + FRICTION_STAMP)
    gst = FRICTION_GST * 2 * value_inr * FRICTION_EXCHANGE
    return round(sell + buy + gst, 2)


def fetch_live_candles(symbol, interval="5m", period="5d"):
    if not HAS_SMC:
        raise SelfTesterError("trader-smc is required")
    return smc.fetch_candles(symbol, interval, period)

def is_market_hours(now=None):
    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    now = now or _dt.datetime.now(ist)
    now = now.replace(tzinfo=ist) if now.tzinfo is None else now.astimezone(ist)
    try:
        if not kronos or not kronos.is_nse_trading_day(now.date()):
            return False
    except kronos.KronosExtendedError:
        return False
    return (9, 15) <= (now.hour, now.minute) < (15, 30)

@_ledger_transaction
def detect_and_log_shadow_trade(symbol, candles, kronos_predictor=None):
    """Log a pending one-share limit hypothesis once per active symbol/setup."""
    if not HAS_SMC:
        raise SelfTesterError("smc_engine module not available")
    symbol = symbol.upper()
    candles = get_closed_candles(candles, interval="5m")
    if len(candles) < 10:
        return None
    state = smc.analyze(candles)
    models = state.get("entry_models", [])
    trend = state["structure"]["trend"]
    if not models or trend not in ("up", "down") or not state.get("three_bs", {}).get("all_three"):
        return None
    model = models[0]
    ledger = load_json(LEDGER_PATH, {"trades": []})
    signal_time = candles[-1]["timestamp"].isoformat()
    trade_id = "%s_%s_%s" % (symbol, model["model"], signal_time)
    if any(t.get("id") == trade_id or (t.get("symbol") == symbol and t.get("status") in ("pending", "open")) for t in ledger["trades"]):
        return None
    entry = candles[-1]["close"]
    dr = state.get("dealing_range") or {}
    if not dr:
        return None
    direction = "buy" if trend == "up" else "sell"
    sl, tp1, tp2 = (dr["low"], dr["equilibrium"], dr["high"]) if direction == "buy" else (dr["high"], dr["equilibrium"], dr["low"])
    ordered = sl < entry < tp1 <= tp2 if direction == "buy" else tp2 <= tp1 < entry < sl
    if not ordered:
        return None
    probs = forecast = forecast_error = None
    if kronos_predictor:
        try:
            fc = kronos_predictor.forecast_with_levels(_candles_to_df(candles), candles[-1]["timestamp"],
                    entry, tp1, tp2, sl, direction, pred_len=24, num_samples=30)
            probs = fc.get("probabilities")
            forecast = fc["mean_trajectory"][:, 3].round(2).tolist()
        except Exception as exc:
            forecast_error = str(exc)
    trade = {"id": trade_id, "symbol": symbol, "model": model["model"], "direction": direction,
             "entry_time": signal_time, "entry_price": entry, "limit_price": entry,
             "sl": sl, "tp1": tp1, "tp2": tp2, "status": "pending", "pending_bars": 0,
             "mfe": 0.0, "mae": 0.0, "friction_inr": round_trip_friction(entry),
             "trend": trend, "three_bs": state.get("three_bs", {}), "killzone": state.get("killzone"),
             "kronos_probabilities": probs, "kronos_forecast": forecast, "kronos_error": forecast_error,
             "exit_policy": "whole position at TP1 or hard stop; stop-first OHLC collisions",
             "simulation_version": 2}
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


@_ledger_transaction
def grade_open_trades(candles, symbol=None):
    """Grade only the supplied symbol, after entry, once per closed candle."""
    ledger = load_json(LEDGER_PATH, {"trades": []})
    active = [t for t in ledger.get("trades", []) if t.get("status") in ("pending", "open")]
    if symbol is None:
        symbols = {t["symbol"] for t in active}
        if len(symbols) > 1:
            raise SelfTesterError("symbol is required when grading a multi-symbol ledger")
        symbol = next(iter(symbols), None)
    candles = get_closed_candles(candles, interval="5m")
    if not candles:
        return ledger
    smc.validate_candles(candles)
    changed = False
    for trade in active:
        if trade["symbol"] != symbol:
            continue
        for c in candles:
            stamp = smc._as_ist(c["timestamp"])
            previous = smc._as_ist(trade.get("last_evaluated_time", trade["entry_time"]))
            if stamp <= previous:
                continue
            changed = True
            trade["last_evaluated_time"] = stamp.isoformat()
            direction = trade["direction"]
            open_fill = False
            if trade["status"] == "pending":
                trade["pending_bars"] = trade.get("pending_bars", 0) + 1
                limit = trade["limit_price"]
                touched = c["low"] <= limit if direction == "buy" else c["high"] >= limit
                if not touched:
                    if trade["pending_bars"] >= 24:
                        trade["status"] = "expired"
                        break
                    continue
                open_fill = c["open"] <= limit if direction == "buy" else c["open"] >= limit
                trade["entry_price"] = min(c["open"], limit) if direction == "buy" else max(c["open"], limit)
                trade["fill_time"] = stamp.isoformat()
                trade["status"] = "open"
                trade["friction_inr"] = round_trip_friction(trade["entry_price"])
            entry = trade["entry_price"]
            fav = c["high"] - entry if direction == "buy" else entry - c["low"]
            adv = entry - c["low"] if direction == "buy" else c["high"] - entry
            # On wick-only entry bars, favorable movement may precede the fill.
            same_fill = trade.get("fill_time") == stamp.isoformat()
            if not same_fill or open_fill:
                trade["mfe"] = max(trade.get("mfe", 0), round(fav, 2))
            trade["mae"] = max(trade.get("mae", 0), round(adv, 2))
            stop = c["low"] <= trade["sl"] if direction == "buy" else c["high"] >= trade["sl"]
            target = c["high"] >= trade["tp1"] if direction == "buy" else c["low"] <= trade["tp1"]
            if stop:
                trade["ambiguous_exit_bar"] = bool(target)
                exit_price = min(trade["sl"], c["open"]) if direction == "buy" else max(trade["sl"], c["open"])
                trade["status"] = "sl_hit"
            elif target and (not same_fill or open_fill):
                exit_price = trade["tp1"]
                trade["status"] = "tp1_hit"
            else:
                continue
            trade["exit_time"] = stamp.isoformat()
            trade["exit_price"] = exit_price
            gross = exit_price - entry if direction == "buy" else entry - exit_price
            trade["pnl"] = round(gross - trade["friction_inr"], 2)
            break
    if changed:
        save_json(LEDGER_PATH, ledger)
    return ledger

def update_calibration(ledger):
    """Compute per-model and per-symbol win rates and update
    calibration_weights.json."""
    trades = [t for t in ledger.get("trades", []) if t.get("simulation_version") == 2]
    closed = [t for t in trades if t["status"] in ("tp1_hit", "tp2_hit", "sl_hit")]

    by_model = {}
    by_symbol = {}
    for t in closed:
        for key, bag in (("model", by_model), ("symbol", by_symbol)):
            k = t[key]
            if k not in bag:
                bag[k] = {"wins": 0, "losses": 0, "total_pnl": 0.0}
            if t.get("pnl", 0) > 0:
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
        "updated_at": _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=5, minutes=30))).replace(microsecond=0).isoformat(),
        "interpretation": "descriptive paper statistics; thresholds are not automatically fitted",
        "total_trades": len(trades),
        "closed_trades": len(closed),
        "by_model": {k: v for k, v in by_model.items()},
        "by_symbol": {k: v for k, v in by_symbol.items()},
        "calibration": cal,
    }
    save_json(CALIBRATION_PATH, result)
    return result


@_ledger_transaction
def update_current_calibration():
    """Read and summarize the current ledger under the same writer lock."""
    return update_calibration(load_json(LEDGER_PATH, {"trades": []}))


@_ledger_transaction
def reset_state():
    """Reset only when another ledger mutation is not in progress."""
    save_json(LEDGER_PATH, {"trades": []})
    save_json(CALIBRATION_PATH, {})


def run_once(symbols, use_kronos=True):
    """One full self-test cycle: fetch data, detect setups, log shadow trades,
    grade open trades, update calibration. Returns a summary dict."""
    global _PREDICTOR
    kronos_pred = _PREDICTOR
    kronos_error = None
    if use_kronos and not HAS_KRONOS:
        kronos_error = "Kronos module unavailable"
    if use_kronos and kronos_pred is None and HAS_KRONOS:
        try:
            kronos_pred = kronos.KronosExtendedPredictor()
            _PREDICTOR = kronos_pred
        except Exception as exc:
            kronos_pred = None
            kronos_error = str(exc)

    results = {"timestamp": _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=5, minutes=30))).replace(microsecond=0).isoformat(),
               "market_open": is_market_hours(),
               "symbols": {}, "new_trades": [], "graded": 0,
               "kronos_requested": use_kronos, "kronos_available": bool(use_kronos and kronos_pred),
               "kronos_error": kronos_error}

    for sym in dict.fromkeys(s.upper() for s in symbols):
        try:
            candles = fetch_live_candles(sym)
        except Exception as exc:
            results["symbols"][sym] = {"error": str(exc)}
            continue

        # Isolate malformed feed data or a grading failure to its symbol.
        try:
            ledger_before = load_json(LEDGER_PATH, {"trades": []})
            closed_before = sum(t["status"] in ("tp1_hit", "tp2_hit", "sl_hit") for t in ledger_before["trades"])
            grade_open_trades(candles, symbol=sym)
            ledger_after = load_json(LEDGER_PATH, {"trades": []})
            closed_after = sum(t["status"] in ("tp1_hit", "tp2_hit", "sl_hit") for t in ledger_after["trades"])
            results["graded"] += closed_after - closed_before
        except Exception as exc:
            results["symbols"][sym] = {"error": "grading failed: %s" % exc}
            continue

        # Detect new setups
        try:
            trade = detect_and_log_shadow_trade(sym, candles, kronos_pred if use_kronos else None) if results["market_open"] else None
        except (SelfTesterError, smc.SMCEngineError) as exc:
            results["symbols"][sym] = {"error": str(exc)}
            continue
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
    try:
        update_current_calibration()
        results["calibration_updated"] = True
    except (SelfTesterError, OSError, ValueError) as exc:
        results["calibration_updated"] = False
        results["calibration_error"] = str(exc)
    return results


def run_loop(symbols, interval_seconds=300, max_iterations=None):
    """Run the self-test in a loop (every 5 minutes by default) during
    NSE market hours. Stops after max_iterations or when market closes."""
    if interval_seconds <= 0 or (max_iterations is not None and max_iterations < 1):
        raise SelfTesterError("interval and max_iterations must be positive")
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


def render_summary(symbol=None):
    """Print a summary of the self-test performance."""
    ledger = load_json(LEDGER_PATH, {"trades": []})
    cal = load_json(CALIBRATION_PATH, {})

    if symbol:
        ledger["trades"] = [t for t in ledger.get("trades", []) if t.get("symbol") == symbol.upper()]
    legacy = sum(t.get("simulation_version") != 2 for t in ledger.get("trades", []))
    ledger["trades"] = [t for t in ledger.get("trades", []) if t.get("simulation_version") == 2]
    lines = ["=== SELF-TEST SUMMARY ===", "Legacy observations excluded: %d" % legacy]
    lines.append("Total shadow trades: %d" % len(ledger.get("trades", [])))
    closed = [t for t in ledger.get("trades", [])
              if t["status"] in ("tp1_hit", "tp2_hit", "sl_hit")]
    lines.append("Closed trades: %d" % len(closed))

    wins = [t for t in closed if t.get("pnl", 0) > 0]
    losses = [t for t in closed if t.get("pnl", 0) <= 0]
    total = len(closed)
    wr = len(wins) / total if total else 0
    lines.append("Win rate: %.1f%% (%d wins / %d losses)" % (
        wr * 100, len(wins), len(losses)))

    total_pnl = sum(t.get("pnl", 0) for t in closed)
    lines.append("Net P&L (after friction): %s%.2f" % (
        "+" if total_pnl >= 0 else "", total_pnl))

    if cal.get("calibration") and not symbol:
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
        reset_state()
        print("Self-test ledger and calibration cleared.")
        return 0

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (SelfTesterError, OSError, ValueError) as exc:
        print("self-tester: %s" % exc, file=sys.stderr)
        sys.exit(2)
