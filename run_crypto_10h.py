#!/usr/bin/env python3
"""Legacy 10-hour SMC crypto paper experiment. No live broker execution.

Uses the implemented SMC candidates, BTC macro check, risk gates and local
paper accounting on sampled crypto candles. The data adapter tries Binance
and then Yahoo. This runner does not call Kronos or a broker. Each fresh run
writes to a new paper_runs subdirectory.

Usage: python run_crypto_10h.py [--duration 36000] [--dry-run]
"""

import argparse
import datetime as _dt
import json
import math
import os
import signal
import sys
import time
import traceback
import uuid


_ROOT = os.path.dirname(os.path.abspath(__file__))
for _p in ("trader-smc", "trader-risk", "trader-brain"):
    _path = os.path.join(_ROOT, _p)
    if os.path.isdir(_path) and _path not in sys.path:
        sys.path.insert(0, _path)

try:
    import smc_engine as smc
    HAS_SMC = True
except Exception:
    smc = None
    HAS_SMC = False

try:
    import check as risk_gates
    HAS_RISK_GATES = True
except Exception:
    risk_gates = None
    HAS_RISK_GATES = False

from trader_india_utils import (inr, fetch_crypto_ohlcv, get_closed_candles,
                                get_active_crypto_killzone, get_usdt_inr_rate)

from paper_runner_utils import (now_ist as _now, restore_time, observed_price, observed_exit,
                                entry_pause_reason, cooldown_state, restore_cooldown, positive_vda_gains)
from trader_india_utils import IST, interval_seconds, atomic_write_json

# ------------------------------------------------------------------- config

SYMBOLS = [
    "BTC-INR", "ETH-INR", "SOL-INR", "BNB-INR", "XRP-INR",
    "ADA-INR", "DOGE-INR", "AVAX-INR", "LINK-INR", "DOT-INR",
]
INITIAL_CAPITAL = 100000.00
MAX_POSITIONS = 3
MAX_ALLOCATION_PCT = 0.20
MAX_RISK_PCT = 0.010
EXCHANGE_FEE_PCT = 0.001
VDA_TAX_RATE = 0.30
VDA_CESS_RATE = 0.04
TDS_RATE = 0.01
HIGH_PRICE_THRESHOLD = 5000.0
FRACTIONAL_PRECISION = 0.0001
SCAN_INTERVAL_SECONDS = 60
SESSION_DURATION_SECONDS = 36000
HTF_INTERVAL = "15m"
LTF_INTERVAL = "5m"

_LEDGER_PATH = os.path.join(_ROOT, "crypto_10h_ledger.json")
ORDERS_LOG = os.path.join(_ROOT, "orders_log.txt")
REPORT_LOG = os.path.join(_ROOT, "crypto_10h_report.txt")
BALANCE_FILE = os.path.join(_ROOT, "initial_balance.txt")
SESSION_STATE = os.path.join(_ROOT, "session_state.json")


def configure_output_dir(path=None):
    """Every new experiment gets its own outputs; existing journals are preserved."""
    global ORDERS_LOG, REPORT_LOG, BALANCE_FILE, _LEDGER_PATH, SESSION_STATE
    folder = os.path.abspath(path or os.path.join(_ROOT, "paper_runs", "crypto_10h_" +
                            _now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]))
    os.makedirs(folder, exist_ok=False)
    ORDERS_LOG = os.path.join(folder, "orders_log.txt")
    REPORT_LOG = os.path.join(folder, "report.txt")
    BALANCE_FILE = os.path.join(folder, "initial_balance.txt")
    _LEDGER_PATH = os.path.join(folder, "paper_ledger.json")
    SESSION_STATE = os.path.join(folder, "session_state.json")
    return folder


class SessionState:
    def __init__(self):
        self.cash = INITIAL_CAPITAL
        self.start_time = None
        self.positions = {}
        self.order_counter = 0
        self.realized_pnl = 0.0
        self.total_fees = 0.0
        self.tds_total = 0.0
        self.tds_withheld = 0.0
        self.wins = 0
        self.losses = 0
        self.peak_equity = INITIAL_CAPITAL
        self.max_drawdown = 0.0
        self.model_stats = {}
        self.trade_log = []
        self.running = True
        self.entry_pause_until = None
        self.loss_pause_at_count = None
        self.current_prices = {}

    def equity(self, prices):
        pos_val = 0.0
        for sym, pos in self.positions.items():
            p = prices.get(sym, pos.get("entry_price", 0))
            pos_val += pos["quantity"] * p
        return self.cash + pos_val + self.tds_withheld


# ------------------------------------------------------------------- sizing

def size_position(symbol, price, cash_available, risk_per_trade, sl_distance):
    """Position sizing: whole units under 5000 INR, fractional (0.0001) above."""
    if any(not math.isfinite(float(v)) or float(v) <= 0 for v in (price, sl_distance, cash_available, risk_per_trade)):
        return 0, 0.0
    by_risk = risk_per_trade / (sl_distance + 2 * price * EXCHANGE_FEE_PCT)
    by_alloc = (INITIAL_CAPITAL * MAX_ALLOCATION_PCT) / price
    by_cash = cash_available / price
    raw_qty = min(by_risk, by_alloc, by_cash)
    if price >= HIGH_PRICE_THRESHOLD:
        qty = math.floor(raw_qty / FRACTIONAL_PRECISION) * FRACTIONAL_PRECISION
        qty = round(qty, 4)
    else:
        qty = math.floor(raw_qty)
    if qty <= 0:
        return 0, 0.0
    gross = round(qty * price, 2)
    fee = round(gross * EXCHANGE_FEE_PCT, 2)
    if gross + fee > cash_available:
        if price >= HIGH_PRICE_THRESHOLD:
            qty = math.floor((cash_available / (1 + EXCHANGE_FEE_PCT)) / price
                             / FRACTIONAL_PRECISION) * FRACTIONAL_PRECISION
            qty = round(qty, 4)
        else:
            qty = math.floor((cash_available / (1 + EXCHANGE_FEE_PCT)) / price)
        gross = round(qty * price, 2)
        if qty <= 0:
            return 0, 0.0
    return qty, gross


# ------------------------------------------------------------------- logging

def log_order(session, order_id, ts, side, pair, qty, price, gross, fee,
              sl, tp, model_info, realized_pnl=None):
    fee = round(gross * EXCHANGE_FEE_PCT, 2) if fee == 0 else fee
    pnl_str = ("%.2f" % realized_pnl) if realized_pnl is not None else "-"
    row = ("%s | %s | %s | %s | %.4f | %.2f | %.2f | %.2f | %.2f | %.2f | %s | %.2f | %s\n" % (
        order_id, ts.strftime("%Y-%m-%d %H:%M:%S IST"), side, pair,
        qty, price, gross, fee, sl if sl else 0, tp if tp else 0,
        model_info, session.cash, pnl_str))
    with open(ORDERS_LOG, "a", encoding="utf-8") as f:
        f.write(row)
        f.flush()
        f.close()


def update_report(session, current_prices, elapsed, force_final=False):
    """Write the live/final report snapshot to crypto_10h_report.txt."""
    equity = session.equity(current_prices)
    total_trades = session.wins + session.losses
    win_rate = (session.wins / total_trades * 100) if total_trades else 0
    net_pnl = equity - INITIAL_CAPITAL
    net_pct = (net_pnl / INITIAL_CAPITAL * 100)
    vda_tax = positive_vda_gains(session.trade_log) * VDA_TAX_RATE
    vda_cess = vda_tax * VDA_CESS_RATE
    vda_total = vda_tax + vda_cess

    lines = []
    lines.append("=" * 70)
    lines.append("AUTONOMOUS 10-HOUR CRYPTO PAPER-TRADING REPORT")
    lines.append("=" * 70)
    lines.append("Session Start: %s" % (
        session.start_time.strftime("%Y-%m-%d %H:%M:%S IST")
        if session.start_time else "n/a"))
    lines.append("Elapsed: %s / 10 hours" % _fmt_elapsed(elapsed))
    lines.append("Status: %s" % ("FINAL" if force_final else "LIVE"))
    lines.append("")
    lines.append("--- EXECUTIVE SUMMARY ---")
    lines.append("Initial Balance:    %s INR" % _fmt(INITIAL_CAPITAL))
    lines.append("Current Equity:     %s INR" % _fmt(equity))
    lines.append("Cash Balance:       %s INR" % _fmt(session.cash))
    lines.append("Open Positions:     %d" % len(session.positions))
    lines.append("Net P&L:            %s INR (%+.2f%%)" % (_fmt(net_pnl), net_pct))
    lines.append("Realized P&L:       %s INR" % _fmt(session.realized_pnl))
    lines.append("Total Fees Paid:    %s INR" % _fmt(session.total_fees))
    lines.append("VDA Tax (30%%):      %s INR" % _fmt(vda_tax))
    lines.append("Cess (4%%):          %s INR" % _fmt(vda_cess))
    lines.append("Illustrative VDA tax on recorded positive gains: %s INR" % _fmt(vda_total))
    lines.append("Tax estimate excludes surcharge; legacy missing trade details limit completeness.")
    lines.append("Post-Tax P&L:       %s INR" % _fmt(net_pnl - vda_total))
    lines.append("TDS Tracked (1%%):   %s INR" % _fmt(session.tds_total))
    lines.append("")
    lines.append("--- STRATEGY METRICS ---")
    lines.append("Total Trades:       %d" % total_trades)
    lines.append("Wins:               %d" % session.wins)
    lines.append("Losses:             %d" % session.losses)
    lines.append("Win Rate:           %.1f%%" % win_rate)
    avg_win = 0.0
    avg_loss = 0.0
    best = None
    worst = None
    for t in session.trade_log:
        if t["pnl"] > 0:
            avg_win += t["pnl"]
            if best is None or t["pnl"] > best["pnl"]:
                best = t
        else:
            avg_loss += abs(t["pnl"])
            if worst is None or t["pnl"] < worst["pnl"]:
                worst = t
    if session.wins:
        avg_win /= session.wins
    if session.losses:
        avg_loss /= session.losses
    profit_factor = (avg_win * session.wins / max(avg_loss * session.losses, 0.01)
                     if session.losses else float("inf"))
    expectancy = (avg_win * session.wins - avg_loss * session.losses) / max(total_trades, 1)
    lines.append("Average Win:        %s INR" % _fmt(avg_win))
    lines.append("Average Loss:       %s INR" % _fmt(avg_loss))
    lines.append("Profit Factor:      %.2f" % profit_factor)
    lines.append("Expectancy/Trade:   %s INR" % _fmt(expectancy))
    if best:
        lines.append("Best Trade:         %s (+%s INR)" % (best["pair"], _fmt(best["pnl"])))
    if worst:
        lines.append("Worst Trade:        %s (%s INR)" % (worst["pair"], _fmt(worst["pnl"])))
    lines.append("Max Drawdown:       %.2f%% (%s INR)" % (
        session.max_drawdown * 100,
        _fmt(session.peak_equity * session.max_drawdown)))
    lines.append("")
    lines.append("--- SKILL BREAKDOWN (by entry model) ---")
    for model, stats in sorted(session.model_stats.items()):
        lines.append("  %s: %d trades, %d wins, %d losses" % (
            model, stats["total"], stats["wins"], stats["losses"]))
    lines.append("")
    lines.append("--- OPEN POSITIONS ---")
    if session.positions:
        lines.append("  %-12s %10s %14s %14s %14s %14s" % (
            "Pair", "Qty", "Entry", "Current", "SL", "TP"))
        for sym, pos in session.positions.items():
            cp = current_prices.get(sym, pos["entry_price"])
            lines.append("  %-12s %10.4f %14.2f %14.2f %14.2f %14.2f" % (
                sym, pos["quantity"], pos["entry_price"], cp,
                pos.get("sl", 0), pos.get("tp", 0)))
    else:
        lines.append("  (none)")
    lines.append("")

    if session.trade_log:
        lines.append("--- COMPLETE TRADE-BY-TRADE AUDIT ---")
        lines.append("  %-4s %-12s %-6s %10s %14s %14s %12s %10s" % (
            "#", "Pair", "Side", "Qty", "Entry", "Exit", "PnL(INR)", "Duration"))
        for i, t in enumerate(session.trade_log, 1):
            lines.append("  %-4d %-12s %-6s %10.4f %14.2f %14.2f %+12.2f %10s" % (
                i, t["pair"], t["side"], t["quantity"],
                t["entry_price"], t.get("exit_price", 0),
                t["pnl"], t.get("duration", "-")))
    lines.append("")
    lines.append("--- UNIVERSE PRICES ---")
    for sym in SYMBOLS:
        p = current_prices.get(sym)
        lines.append("  %-12s %s" % (sym, _fmt(p) if p else "n/a"))
    lines.append("")
    lines.append("=" * 70)
    lines.append("Paper trading only. Not financial advice.")
    lines.append("Legacy SMC paper experiment; no Kronos forecasts or broker fills.")
    lines.append("Exits use sampled prices only; intrabar stop/target sequencing is unobserved.")
    lines.append("=" * 70)

    with open(REPORT_LOG, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
        f.write("\n")
        f.flush()


def _fmt(v):
    if v is None:
        return "n/a"
    return "{:,.2f}".format(round(v, 2))


def _fmt_elapsed(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return "%02d:%02d:%02d" % (h, m, s)


# ------------------------------------------------------------------- trading

def scan_and_trade(session, current_prices, cooldown_tracker=None):
    """One scan cycle with all Crypto Mode gates:
    - Closed-candle SMC analysis (live tick only for SL/TP)
    - BTC macro regime gate (vetoes altcoin buys when BTC bearish)
    - Fee-aware min R:R gate (min 0.60% SL, min 1.20% TP, min 2.0R net)
    - LTF displacement confirmation (M2/M4 in crypto)
    - Correlated exposure cap (max 2 alt + 1 BTC)
    - Session circuit breaker (drawdown >= 2.5% or 4 consecutive losses)
    - 30-minute symbol cooldown after sell (60 min after 2 consecutive losses)
    - Breakeven stop ratchet at +1.0R
    """
    now = _now()
    new_positions_opened = 0
    if cooldown_tracker is None:
        cooldown_tracker = risk_gates.CooldownTracker() if HAS_RISK_GATES else None

    # === PHASE 1: Check existing positions for SL/TP/exit/breakeven ratchet ===
    for sym in list(session.positions.keys()):
        pos = session.positions[sym]
        try:
            raw_ltf = fetch_crypto_ohlcv(sym, LTF_INTERVAL, 200)
            if not raw_ltf:
                continue
            closed_ltf = get_closed_candles(raw_ltf, interval=LTF_INTERVAL)
            latest = raw_ltf[-1]
            now = _now()
            cp = observed_price(raw_ltf, LTF_INTERVAL, now)
            current_prices[sym] = cp

            # Candle ranges may predate entry; only a new sampled price can exit.
            exit_observation = observed_exit(pos, cp)
            if exit_observation:
                _close_position(session, sym, exit_observation[0], current_prices,
                                exit_observation[1], now, cooldown_tracker)
                continue

            # Breakeven stop ratchet at +1.0R
            if HAS_RISK_GATES:
                new_sl, ratcheted = risk_gates.compute_breakeven_ratchet(
                    pos["entry_price"], cp, pos["sl"], "long")
                if ratcheted:
                    pos["sl"] = new_sl
                    _log_error("BREAKEVEN RATCHET: %s SL moved to %s" % (
                        sym, inr(new_sl)))

            # Structural CHoCH exit (only on closed candles, crypto rule fix C)
            if HAS_SMC and len(closed_ltf) >= 10:
                if smc.is_structural_choch_exit(closed_ltf, entry_trend="up"):
                    _close_position(session, sym, cp, current_prices,
                                    "STRUCTURAL_CHoCH_EXIT", now, cooldown_tracker)
                    continue

        except Exception as exc:
            _log_error("position check %s: %s" % (sym, exc))

    pause = entry_pause_reason(session, risk_gates if HAS_RISK_GATES else None, current_prices, now)
    if pause:
        _log_error("NEW ENTRIES PAUSED: %s; protective exits remain active" % pause)
        return 0

    # === PHASE 2: BTC macro regime gate ===
    btc_bearish = True  # Missing macro data cannot permit new altcoin entries.
    if HAS_SMC:
        try:
            from brain_cli import check_btc_macro_regime
            btc_regime = check_btc_macro_regime()
            known = all(btc_regime.get(key) in ("up", "down") for key in ("btc_1h_trend", "btc_15m_trend"))
            btc_bearish = not known or btc_regime.get("bearish", True)
            if btc_bearish:
                _log_error("BTC MACRO GATE: BTC is bearish (%s 1H, %s 15m). "
                           "All altcoin buys vetoed." % (
                               btc_regime.get("btc_1h_trend", "unknown"),
                               btc_regime.get("btc_15m_trend", "unknown")))
        except Exception as exc:
            _log_error("BTC macro unavailable; altcoin entries blocked: %s" % exc)

    # === PHASE 3: Scan for new entry opportunities ===
    if len(session.positions) >= MAX_POSITIONS:
        return new_positions_opened

    for sym in SYMBOLS:
        if sym in session.positions:
            continue
        if len(session.positions) >= MAX_POSITIONS:
            break

        # Cooldown check
        if cooldown_tracker and not cooldown_tracker.is_cooled_down(sym):
            remaining = cooldown_tracker.minutes_remaining(sym)
            if remaining > 0:
                continue

        # Correlated exposure cap
        if HAS_RISK_GATES:
            cap_ok, cap_reason = risk_gates.check_correlated_exposure(
                list(session.positions.keys()), sym)
            if not cap_ok:
                continue

        try:
            # Fetch 15m HTF and 5m LTF (Binance primary, Yahoo fallback)
            raw_htf = fetch_crypto_ohlcv(sym, HTF_INTERVAL, 500)
            raw_ltf = fetch_crypto_ohlcv(sym, LTF_INTERVAL, 200)
            if not raw_htf or not raw_ltf or len(raw_htf) < 20 or len(raw_ltf) < 10:
                continue

            closed_htf = get_closed_candles(raw_htf, interval=HTF_INTERVAL)
            closed_ltf = get_closed_candles(raw_ltf, interval=LTF_INTERVAL)
            if len(closed_htf) < 20 or len(closed_ltf) < 10:
                continue

            now = _now()
            price = observed_price(raw_ltf, LTF_INTERVAL, now)
            observed_price(raw_htf, HTF_INTERVAL, now)
            current_prices[sym] = price

            if not HAS_SMC:
                continue

            # Run SMC on closed candles (crypto mode: strips unclosed candle)
            htf_state = smc.analyze(closed_htf, market="crypto")
            htf_trend = htf_state["structure"]["trend"]
            dr = htf_state.get("dealing_range")
            if not dr:
                continue
            zone = dr.get("zone", "")

            # Run SMC on 5m closed candles (LTF trigger)
            ltf_state = smc.analyze(closed_ltf, market="crypto")
            models = ltf_state.get("entry_models", [])
            three_bs = ltf_state.get("three_bs", {})

            if not models:
                continue

            model = models[0]
            model_name = model["model"]

            # === Entry criteria (Playbook Ch 6/7/10 + Crypto Mode gates) ===
            # 1. HTF trend must be UP
            if htf_trend != "up":
                continue
            # 2. Must be in DISCOUNT zone
            if zone != "discount":
                continue
            # 3. 3 B's at least partially aligned
            if not three_bs.get("all_three") or ltf_state["structure"]["trend"] != "up":
                continue
            # 4. Must have a valid entry model
            if model_name not in ("M1_IDM_SWEEP", "M2_FIRST_OB",
                                  "M4_EXTREME_OB"):
                continue
            # 5. BTC macro regime gate (altcoins only)
            if btc_bearish and "BTC" not in sym.upper():
                _log_error("BTC GATE VETO: %s skipped (BTC bearish)" % sym)
                continue
            # 6. Crypto M2/M4 must have LTF displacement confirmation
            if market_is_crypto and model_name in ("M2_FIRST_OB", "M4_EXTREME_OB"):
                if not model.get("ltf_confirmed"):
                    continue

            # === Compute SL and TP from the dealing range ===
            sl = dr["low"]
            tp = dr["high"]
            if sl >= price or tp <= price:
                continue
            sl_distance = price - sl
            if sl_distance <= 0:
                continue

            # === Fee-aware gate (min 0.60% SL, min 1.20% TP, min 2.0R net) ===
            if HAS_RISK_GATES:
                fee_ok, fee_reasons = risk_gates.check_crypto_fee_gates(
                    price, sl, tp)
                if not fee_ok:
                    _log_error("FEE GATE: %s rejected: %s" % (
                        sym, "; ".join(fee_reasons)))
                    continue

            # === Risk sizing ===
            risk_per_trade = session.equity(current_prices) * MAX_RISK_PCT
            qty, gross = size_position(sym, price, session.cash,
                                       risk_per_trade, sl_distance)
            if qty <= 0 or gross <= 0:
                continue

            fee = round(gross * EXCHANGE_FEE_PCT, 2)
            if gross + fee > session.cash:
                continue

            # === Execute ===
            session.order_counter += 1
            order_id = "ORD-%04d" % session.order_counter
            session.cash -= (gross + fee)
            session.total_fees += fee
            session.positions[sym] = {
                "order_id": order_id,
                "quantity": qty,
                "entry_price": price,
                "entry_time": now,
                "sl": sl,
                "tp": tp,
                "gross": gross,
                "fee": fee,
                "model": model_name,
                "trend_at_entry": htf_trend,
                "ltf_confirmed": model.get("ltf_confirmed", False),
                "confluence": "HTF:%s|%s|%s%s|3B:%s/%s/%s" % (
                    htf_trend, zone, model_name,
                    "+LTF" if model.get("ltf_confirmed") else "",
                    three_bs.get("liquidity_taken", False),
                    three_bs.get("imbalance_rebalanced", False),
                    three_bs.get("mss_done", False)),
            }
            if model_name not in session.model_stats:
                session.model_stats[model_name] = {"total": 0, "wins": 0, "losses": 0}
            session.model_stats[model_name]["total"] += 1

            log_order(session, order_id, now, "BUY", sym, qty, price,
                     gross, fee, sl, tp, session.positions[sym]["confluence"])
            new_positions_opened += 1

        except Exception as exc:
            _log_error("scan %s: %s" % (sym, exc))

    return new_positions_opened


market_is_crypto = True


def _close_position(session, sym, exit_price, current_prices, reason, now,
                    cooldown_tracker=None):
    pos = session.positions.pop(sym)
    qty = pos["quantity"]
    gross_exit = round(qty * exit_price, 2)
    fee = round(gross_exit * EXCHANGE_FEE_PCT, 2)
    tds = round(gross_exit * TDS_RATE, 2)
    session.cash += (gross_exit - fee - tds)
    session.total_fees += fee
    session.tds_total += tds
    session.tds_withheld += tds

    buy_gross = pos["gross"]
    pnl = round(gross_exit - buy_gross - fee - pos["fee"], 2)
    session.realized_pnl += pnl

    was_loss = pnl <= 0
    if pnl > 0:
        session.wins += 1
        if pos["model"] in session.model_stats:
            session.model_stats[pos["model"]]["wins"] += 1
    else:
        session.losses += 1
        if pos["model"] in session.model_stats:
            session.model_stats[pos["model"]]["losses"] += 1

    # Record in the cooldown tracker to prevent same-cycle/next-cycle rebuys
    if cooldown_tracker:
        cooldown_tracker.record_sell(sym, was_loss=was_loss)

    duration = (now - restore_time(pos["entry_time"])).total_seconds()
    dur_str = _fmt_elapsed(duration)
    session.trade_log.append({
        "pair": sym, "side": "LONG", "quantity": qty,
        "entry_price": pos["entry_price"], "exit_price": exit_price,
        "pnl": pnl, "duration": dur_str, "model": pos["model"],
        "taxable_gain": max(0, gross_exit - buy_gross),
        "entry_time": restore_time(pos["entry_time"]).isoformat(), "exit_time": now.isoformat(),
        "reason": reason,
    })

    session.order_counter += 1
    order_id = "ORD-%04d" % session.order_counter
    confluence = "%s|EXIT:%s" % (pos["confluence"], reason)
    log_order(session, order_id, now, "SELL", sym, qty, exit_price,
              gross_exit, fee, 0, 0, confluence, realized_pnl=pnl)

    # Track drawdown
    eq = session.equity(current_prices)
    session.peak_equity = max(session.peak_equity, eq)
    dd = 1 - (eq / session.peak_equity)
    session.max_drawdown = max(session.max_drawdown, dd)


def _force_close_all(session, current_prices, now):
    for sym in list(session.positions.keys()):
        pos = session.positions[sym]
        try:
            now = _now()
            cp = observed_price(fetch_crypto_ohlcv(sym, LTF_INTERVAL, 2), LTF_INTERVAL, now)
        except Exception as exc:
            _log_error("Unresolved final paper position %s: no fresh observation (%s)" % (sym, exc))
            continue
        current_prices[sym] = cp
        _close_position(session, sym, cp, current_prices, "FORCE_CLOSE_10H", now)


# ------------------------------------------------------------------- ledger

def update_ledger(session, current_prices):
    """Sync to trader-orchestrator state ledger + persist session state for crash recovery."""
    os.makedirs(os.path.dirname(_LEDGER_PATH), exist_ok=True)
    ledger = {"trades": []}
    for t in session.trade_log:
        ledger["trades"].append({
            "symbol": t["pair"], "model": t.get("model", "unknown"),
            "direction": "buy", "status": "closed",
            "entry_price": t["entry_price"], "exit_price": t.get("exit_price", 0),
            "pnl": t["pnl"], "entry_time": t.get("entry_time", ""),
            "mfe": 0, "mae": 0,
        })
    for sym, pos in session.positions.items():
        cp = current_prices.get(sym, pos["entry_price"])
        unrealized = round((cp - pos["entry_price"]) * pos["quantity"], 2)
        ledger["trades"].append({
            "symbol": sym, "model": pos.get("model", "unknown"),
            "direction": "buy", "status": "open",
            "entry_price": pos["entry_price"],
            "sl": pos.get("sl"), "tp": pos.get("tp"),
            "entry_time": pos["entry_time"].isoformat(),
            "unrealized_pnl": unrealized,
        })
    ledger["execution_model"] = "legacy_paper_observed_price_only"
    atomic_write_json(_LEDGER_PATH, ledger)

    # Persist session state for crash recovery
    state_file = SESSION_STATE
    state = {
        "start_time": session.start_time.isoformat(),
        "execution_model": "legacy_paper_observed_price_only",
        "cash": session.cash,
        "order_counter": session.order_counter,
        "realized_pnl": session.realized_pnl,
        "total_fees": session.total_fees,
        "tds_total": session.tds_total,
            "tds_withheld": session.tds_withheld,
        "wins": session.wins,
        "losses": session.losses,
        "peak_equity": session.peak_equity,
        "max_drawdown": session.max_drawdown,
        "model_stats": session.model_stats,
        "trade_log": session.trade_log,
        "positions": {
            sym: {
                "order_id": pos["order_id"],
                "quantity": pos["quantity"],
                "entry_price": pos["entry_price"],
                "entry_time": pos["entry_time"].isoformat(),
                "sl": pos["sl"],
                "tp": pos["tp"],
                "gross": pos["gross"],
                "fee": pos["fee"],
                "model": pos["model"],
                "trend_at_entry": pos["trend_at_entry"],
                "confluence": pos["confluence"],
            }
            for sym, pos in session.positions.items()
        },
    }
    atomic_write_json(state_file, state)


# ------------------------------------------------------------------- misc

def _log_error(msg):
    with open(ORDERS_LOG, "a", encoding="utf-8") as f:
        f.write("ERROR | %s | %s\n" % (
            _now().strftime("%Y-%m-%d %H:%M:%S"), msg))
        f.flush()


def _signal_handler(signum, frame):
    _log_error("Signal %d received, shutting down gracefully" % signum)
    if hasattr(_signal_handler, "session"):
        _signal_handler.session.running = False


# ------------------------------------------------------------------- main loop

def run_session(duration=SESSION_DURATION_SECONDS, output_dir=None):
    folder = configure_output_dir(output_dir)
    print("New isolated paper experiment: %s" % folder)
    session = SessionState()
    cooldown_tracker = (risk_gates.CooldownTracker()
                        if HAS_RISK_GATES else None)
    _signal_handler.session = session
    signal.signal(signal.SIGINT, _signal_handler)

    session.start_time = _now()
    print("Session started: %s" % session.start_time)
    print("Symbols: %s" % ", ".join(SYMBOLS))
    print("SMC engine: %s | Risk gates: %s | Legacy paper experiment" % (HAS_SMC, HAS_RISK_GATES))
    print("Initial capital: %s INR" % _fmt(INITIAL_CAPITAL))
    print("Duration: %d seconds (%d hours)" % (duration, duration // 3600))

    # Write initial_balance.txt
    with open(BALANCE_FILE, "w", encoding="utf-8") as f:
        f.write("AUTONOMOUS 10-HOUR CRYPTO PAPER-TRADING SESSION\n")
        f.write("=" * 50 + "\n")
        f.write("Initial Capital: %.2f INR\n" % INITIAL_CAPITAL)
        f.write("Session Start: %s IST\n" % session.start_time.strftime("%Y-%m-%d %H:%M:%S"))
        f.write("Target Duration: 10 hours (%d seconds)\n" % duration)
        f.write("Mode: PAPER TRADING (no real orders)\n")
        f.write("Direction: Spot long-only (BUY to open, SELL to close)\n")
        f.write("Max Positions: %d\n" % MAX_POSITIONS)
        f.write("Max Allocation: %d%% per trade (%s INR)\n" % (
            MAX_ALLOCATION_PCT * 100, _fmt(INITIAL_CAPITAL * MAX_ALLOCATION_PCT)))
        f.write("Max Risk: %.1f%% per trade (%s INR)\n" % (
            MAX_RISK_PCT * 100, _fmt(INITIAL_CAPITAL * MAX_RISK_PCT)))
        f.write("Exchange Fee: 0.10%%\n")
        f.write("VDA Tax: 30%% + 4%% cess on positive gains\n")
        f.write("TDS on sells: 1%%\n\n")
        f.write("Active Skills:\n")
        for skill in ("trader-smc (implemented SMC candidates)",
                      "trader-brain (BTC macro check only)",
                      "trader-risk (crypto entry gates)",
                      "local paper accounting and illustrative VDA/TDS estimates"):
            f.write("  - %s\n" % skill)
        f.write("\nUniverse:\n")
        for sym in SYMBOLS:
            f.write("  - %s\n" % sym)
        f.write("\n" + "=" * 50 + "\n")
        f.flush()

    current_prices = dict(session.current_prices)
    cycle = 0

    while session.running:
        elapsed = (_now() - session.start_time).total_seconds()
        if elapsed >= duration:
            print("\n10-hour duration reached. Force-closing all positions...")
            _force_close_all(session, current_prices, _now())
            update_report(session, current_prices, elapsed, force_final=True)
            update_ledger(session, current_prices)
            print("Final equity: %s INR" % _fmt(session.equity(current_prices)))
            print("Session complete.")
            break

        cycle += 1
        try:
            opened = scan_and_trade(session, current_prices,
                                    cooldown_tracker=cooldown_tracker)
            equity = session.equity(current_prices)
            session.peak_equity = max(session.peak_equity, equity)
            dd = 1 - (equity / session.peak_equity)
            session.max_drawdown = max(session.max_drawdown, dd)

            update_report(session, current_prices, elapsed)
            update_ledger(session, current_prices)

            print("\r[%s] cycle %d | equity %s | positions %d | PnL %s | %s  " % (
                _fmt_elapsed(elapsed), cycle, _fmt(equity),
                len(session.positions), _fmt(session.realized_pnl),
                _now().strftime("%H:%M:%S")), end="", flush=True)

        except KeyboardInterrupt:
            break
        except Exception as exc:
            _log_error("cycle %d: %s\n%s" % (cycle, exc, traceback.format_exc()))

        time.sleep(SCAN_INTERVAL_SECONDS)

    update_ledger(session, current_prices)
    print("\nDaemon exiting. Open positions remain recorded if no fresh final quote was available.")


# ------------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description="10-hour autonomous crypto paper-trader")
    ap.add_argument("--duration", type=int, default=SESSION_DURATION_SECONDS)
    ap.add_argument("--dry-run", action="store_true",
                    help="run one paper scan cycle with isolated local outputs")
    ap.add_argument("--output-dir", help="new directory for this experiment; must not already exist")
    args = ap.parse_args()

    if args.dry_run:
        configure_output_dir(args.output_dir)
        session = SessionState()
        session.start_time = _now()
        current_prices = {}
        opened = scan_and_trade(session, current_prices)
        print("Dry-run: %d positions opened, %d prices fetched" % (
            opened, len(current_prices)))
        for sym, p in sorted(current_prices.items()):
            print("  %s: %s INR" % (sym, _fmt(p)))
        return

    run_session(duration=args.duration, output_dir=args.output_dir)


if __name__ == "__main__":
    main()
