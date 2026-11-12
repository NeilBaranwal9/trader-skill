#!/usr/bin/env python3
"""Legacy 30-day SMC crypto paper experiment; no live broker execution.

Runs continuously for 30 days with:
- Network resilience: retries on every failure, auto-restarts on disconnect
- Crash recovery: persists session_state.json every cycle, reloads on restart
- Daily reports: appends to daily_report.txt at midnight IST
- Windows Task Scheduler friendly: exits and restarts cleanly

The daemon self-restarts using a watchdog loop. If the Python process dies,
a wrapper batch file restarts it. The session state is persisted to disk
after scan cycles. Atomic snapshots prevent torn JSON; journal/snapshot writes
are not one transaction, so a crash may still need reconciliation.

Usage: python run_crypto_30d.py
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


_ROOT = os.path.dirname(os.path.abspath(__file__))
for _p in ("trader-smc", "trader-kronos", "trader-orchestrator", "trader-risk", "trader-tax", "trader-brain"):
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
    HAS_RISK = True
except Exception:
    risk_gates = None
    HAS_RISK = False

from trader_india_utils import (inr, fetch_crypto_ohlcv, get_closed_candles,
                                get_active_crypto_killzone, get_usdt_inr_rate)

from paper_runner_utils import (now_ist as _now, restore_time, observed_price, observed_exit,
                                entry_pause_reason, cooldown_state, restore_cooldown, positive_vda_gains, validate_saved_state)
from trader_india_utils import IST, interval_seconds, atomic_write_json

# ------------------------------------------------------------------- config

SYMBOLS = ["BTC-INR", "ETH-INR", "SOL-INR", "BNB-INR", "XRP-INR",
           "ADA-INR", "DOGE-INR", "AVAX-INR", "LINK-INR", "DOT-INR"]
INITIAL_CAPITAL = 100000.00
MAX_POSITIONS = 3
MAX_ALLOCATION_PCT = 0.20
MAX_RISK_PCT = 0.010
EXCHANGE_FEE_PCT = 0.001
TDS_RATE = 0.01
SCAN_INTERVAL_SECONDS = 60
DAY_DURATION_SECONDS = 86400
TOTAL_DAYS = 30
HTF_INTERVAL = "1h"
MTF_INTERVAL = "15m"
LTF_INTERVAL = "5m"

ORDERS_LOG = os.path.join(_ROOT, "orders_log_30d.txt")
DAILY_REPORT = os.path.join(_ROOT, "daily_report.txt")
SESSION_STATE = os.path.join(_ROOT, "session_state_30d.json")
DAEMON_LOG = os.path.join(_ROOT, "daemon_30d.log")
MASTER_REPORT = os.path.join(_ROOT, "REPORT_LOCATION.txt")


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
        self.days_elapsed = 0
        self.cooldown = risk_gates.CooldownTracker() if HAS_RISK else None
        self.daily_pnl = {}
        self.last_report_day = None

    def equity(self, prices):
        pos_val = sum(p["quantity"] * prices.get(s, p.get("entry_price", 0))
                      for s, p in self.positions.items())
        return self.cash + pos_val + self.tds_withheld


# ------------------------------------------------------------------- data

def fetch_candles(symbol, interval="5m", limit=200):
    return fetch_crypto_ohlcv(symbol, interval, limit)


# ------------------------------------------------------------------- sizing

def _crypto_step_size(price):
    if price < 500:
        return 1
    elif price < 10000:
        return 0.01
    elif price < 200000:
        return 0.001
    return 0.0001


def size_position(symbol, price, cash_available, risk_per_trade, sl_distance):
    if any(not math.isfinite(float(v)) or float(v) <= 0 for v in (price, sl_distance, cash_available, risk_per_trade)):
        return 0, 0.0
    step = _crypto_step_size(price)
    by_risk = risk_per_trade / (sl_distance + 2 * price * EXCHANGE_FEE_PCT)
    by_alloc = (INITIAL_CAPITAL * MAX_ALLOCATION_PCT) / price
    by_cash = cash_available / price
    raw_qty = min(by_risk, by_alloc, by_cash)
    qty = math.floor(raw_qty / step) * step
    qty = round(qty, 6)
    if qty <= 0:
        return 0, 0.0
    gross = round(qty * price, 2)
    fee = round(gross * EXCHANGE_FEE_PCT, 2)
    if gross + fee > cash_available:
        qty = math.floor((cash_available / (1 + EXCHANGE_FEE_PCT)) / price / step) * step
        qty = round(qty, 6)
        if qty <= 0:
            return 0, 0.0
        gross = round(qty * price, 2)
    return qty, gross


# ------------------------------------------------------------------- logging

def log_order(session, order_id, ts, side, pair, qty, price, gross, fee,
              sl, tp, model_info, realized_pnl=None):
    fee = round(gross * EXCHANGE_FEE_PCT, 2) if fee == 0 else fee
    pnl_str = ("%.2f" % realized_pnl) if realized_pnl is not None else "-"
    row = ("%s | %s | %s | %s | %.6f | %.2f | %.2f | %.2f | %.2f | %.2f | %s | %.2f | %s\n" % (
        order_id, ts.strftime("%Y-%m-%d %H:%M:%S"), side, pair,
        qty, price, gross, fee, sl if sl else 0, tp if tp else 0,
        model_info, session.cash, pnl_str))
    try:
        with open(ORDERS_LOG, "a", encoding="utf-8") as f:
            f.write(row)
            f.flush()
    except Exception:
        pass


def log_daemon(msg):
    ts = _now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(DAEMON_LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (ts, msg))
            f.flush()
    except Exception:
        pass


def write_daily_report(session, current_prices, day_num, force_final=False, report_date=None):
    """Write a daily report entry (append to daily_report.txt)."""
    today = (report_date or _now().date()).isoformat()
    equity = session.equity(current_prices)
    total_trades = session.wins + session.losses
    win_rate = (session.wins / total_trades * 100) if total_trades else 0
    net_pnl = equity - INITIAL_CAPITAL
    net_pct = net_pnl / INITIAL_CAPITAL * 100

    vda_tax = positive_vda_gains(session.trade_log) * 0.30
    vda_cess = vda_tax * 0.04
    vda_total = vda_tax + vda_cess

    lines = []
    lines.append("")
    lines.append("=" * 70)
    lines.append("DAY %d / %d REPORT: %s%s" % (day_num, TOTAL_DAYS, today,
                                                " [FINAL]" if force_final else ""))
    lines.append("=" * 70)
    lines.append("Equity:           %s INR" % _fmt(equity))
    lines.append("Cash:             %s INR" % _fmt(session.cash))
    lines.append("Open Positions:   %d" % len(session.positions))
    lines.append("Net P&L:          %s INR (%+.2f%%)" % (_fmt(net_pnl), net_pct))
    lines.append("Realized P&L:     %s INR" % _fmt(session.realized_pnl))
    lines.append("Total Fees:       %s INR" % _fmt(session.total_fees))
    lines.append("VDA Tax (30%%+4%%): %s INR" % _fmt(vda_total))
    lines.append("Illustrative tax on recorded positive gains; no loss offsets or surcharge modeled.")
    lines.append("Legacy SMC paper observations; intrabar fills and Kronos performance are not measured.")
    lines.append("TDS Tracked:      %s INR" % _fmt(session.tds_total))
    lines.append("Total Trades:     %d (W:%d L:%d) Win Rate: %.1f%%" % (
        total_trades, session.wins, session.losses, win_rate))
    lines.append("Max Drawdown:     %.2f%% (%s INR)" % (
        session.max_drawdown * 100, _fmt(session.peak_equity * session.max_drawdown)))
    lines.append("")

    lines.append("OPEN POSITIONS:")
    if session.positions:
        for sym, pos in session.positions.items():
            cp = current_prices.get(sym, pos.get("entry_price", 0))
            upnl = round((cp - pos["entry_price"]) * pos["quantity"], 2)
            lines.append("  %s: %.4f units @ Rs %s -> Rs %s (PnL %s)" % (
                sym, pos["quantity"], _fmt(pos["entry_price"]), _fmt(cp), _fmt(upnl)))
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append("TODAY'S CLOSED TRADES:")
    today_trades = [t for t in session.trade_log
                    if t.get("close_date", "") == today]
    if today_trades:
        for t in today_trades:
            lines.append("  %s %s: %s INR (%s)" % (
                t["pair"], t["side"], _fmt(t["pnl"]), t.get("reason", "")))
    else:
        lines.append("  (none closed today)")

    lines.append("")
    lines.append("ALL-TIME MODEL BREAKDOWN:")
    for model, stats in sorted(session.model_stats.items()):
        wr = stats["wins"] / max(stats["wins"] + stats["losses"], 1) * 100
        lines.append("  %s: %d trades, %dW %dL (%.1f%% win)" % (
            model, stats["total"], stats["wins"], stats["losses"], wr))
    lines.append("")
    lines.append("=" * 70)

    try:
        with open(DAILY_REPORT, "a", encoding="utf-8") as f:
            f.write("\n".join(lines))
            f.write("\n")
            f.flush()
    except Exception:
        pass


def _fmt(v):
    if v is None:
        return "n/a"
    return "{:,.2f}".format(round(v, 2))


# ------------------------------------------------------------------- persistence

def save_state(session, current_prices):
    try:
        state = {
            "execution_model": "legacy_paper_observed_price_only",
            "cooldown": cooldown_state(session.cooldown),
            "entry_pause_until": session.entry_pause_until.isoformat() if session.entry_pause_until else None,
            "loss_pause_at_count": session.loss_pause_at_count,
            "start_time": session.start_time.isoformat() if session.start_time else None,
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
            "days_elapsed": session.days_elapsed,
            "last_report_day": session.last_report_day,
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
            "daily_pnl": session.daily_pnl,
            "current_prices": current_prices,
        }
        atomic_write_json(SESSION_STATE, state)
    except Exception as e:
        log_daemon("save_state error: %s" % e)


def load_state(session):
    """Load session state from disk (crash recovery)."""
    if not os.path.isfile(SESSION_STATE):
        log_daemon("No saved state found. Starting fresh.")
        return False
    try:
        with open(SESSION_STATE, encoding="utf-8") as f:
            state = json.load(f)
        validate_saved_state(state)
        session.cash = state.get("cash", INITIAL_CAPITAL)
        session.order_counter = state.get("order_counter", 0)
        session.realized_pnl = state.get("realized_pnl", 0.0)
        session.total_fees = state.get("total_fees", 0.0)
        session.tds_total = state.get("tds_total", 0.0)
        session.tds_withheld = state.get("tds_withheld", 0.0)
        session.wins = state.get("wins", 0)
        session.losses = state.get("losses", 0)
        session.peak_equity = state.get("peak_equity", INITIAL_CAPITAL)
        session.max_drawdown = state.get("max_drawdown", 0.0)
        session.model_stats = state.get("model_stats", {})
        session.days_elapsed = state.get("days_elapsed", 0)
        session.last_report_day = state.get("last_report_day")
        session.trade_log = state.get("trade_log", [])
        session.daily_pnl = state.get("daily_pnl", {})
        session.current_prices = state.get("current_prices", {})
        restore_cooldown(session.cooldown, state.get("cooldown"))
        session.entry_pause_until = restore_time(state["entry_pause_until"]) if state.get("entry_pause_until") else None
        session.loss_pause_at_count = state.get("loss_pause_at_count")
        session.start_time = (restore_time(state["start_time"])
                              if state.get("start_time") else _now())
        for sym, pos in state.get("positions", {}).items():
            session.positions[sym] = {
                "order_id": pos["order_id"],
                "quantity": pos["quantity"],
                "entry_price": pos["entry_price"],
                "entry_time": restore_time(pos["entry_time"]),
                "sl": pos["sl"],
                "tp": pos["tp"],
                "gross": pos["gross"],
                "fee": pos["fee"],
                "model": pos["model"],
                "trend_at_entry": pos["trend_at_entry"],
                "confluence": pos["confluence"],
            }
        log_daemon("State loaded: cash=%s, %d positions, %d closed trades, day %d" % (
            _fmt(session.cash), len(session.positions), len(session.trade_log),
            session.days_elapsed))
        return True
    except Exception as e:
        log_daemon("load_state error: %s" % e)
        raise RuntimeError("saved paper state is unreadable; preserve and repair it before resuming") from e


# ------------------------------------------------------------------- trading

def scan_and_trade(session, current_prices):
    """One scan cycle with all Crypto Mode gates."""
    now = _now()
    new_positions = 0

    # Phase 1: Check existing positions
    for sym in list(session.positions.keys()):
        pos = session.positions[sym]
        try:
            raw = fetch_candles(sym, LTF_INTERVAL, 200)
            if not raw:
                continue
            closed = get_closed_candles(raw, interval=LTF_INTERVAL)
            latest = raw[-1]
            now = _now()
            cp = observed_price(raw, LTF_INTERVAL, now)
            current_prices[sym] = cp

            exit_observation = observed_exit(pos, cp)
            if exit_observation:
                _close_position(session, sym, exit_observation[0], current_prices, exit_observation[1], now)
                continue

            # Breakeven ratchet
            if HAS_RISK:
                new_sl, ratcheted = risk_gates.compute_breakeven_ratchet(
                    pos["entry_price"], cp, pos["sl"], "long")
                if ratcheted:
                    pos["sl"] = new_sl
                    log_daemon("BREAKEVEN RATCHET: %s SL -> %s" % (sym, inr(new_sl)))

            # Structural CHoCH exit
            if HAS_SMC and len(closed) >= 10:
                if smc.is_structural_choch_exit(closed, entry_trend="up"):
                    _close_position(session, sym, cp, current_prices,
                                    "STRUCTURAL_CHoCH_EXIT", now)
                    continue
        except Exception as exc:
            log_daemon("position check %s: %s" % (sym, exc))

    pause = entry_pause_reason(session, risk_gates if HAS_RISK else None, current_prices, now)
    if pause:
        log_daemon("NEW ENTRIES PAUSED: %s; protective exits remain active" % pause)
        return 0

    # Phase 2: Scan for new entries
    if len(session.positions) >= MAX_POSITIONS:
        return new_positions

    # BTC macro gate
    btc_bearish = True
    try:
        raw_btc = fetch_candles("BTC-INR", HTF_INTERVAL, 200)
        raw_btc_mtf = fetch_candles("BTC-INR", MTF_INTERVAL, 200)
        closed_btc = get_closed_candles(raw_btc, interval=HTF_INTERVAL)
        closed_btc_mtf = get_closed_candles(raw_btc_mtf, interval=MTF_INTERVAL)
        observed_price(raw_btc, HTF_INTERVAL, now)
        observed_price(raw_btc_mtf, MTF_INTERVAL, now)
        if HAS_SMC and len(closed_btc) >= 20 and len(closed_btc_mtf) >= 20:
            btc_state = smc.analyze(closed_btc, market="crypto")
            btc_mtf_state = smc.analyze(closed_btc_mtf, market="crypto")
            trends = (btc_state["structure"]["trend"], btc_mtf_state["structure"]["trend"])
            btc_bearish = not all(t in ("up", "down") for t in trends) or all(t == "down" for t in trends)
    except Exception as exc:
        log_daemon("BTC macro unavailable; altcoin entries blocked: %s" % exc)

    for sym in SYMBOLS:
        if sym in session.positions:
            continue
        if len(session.positions) >= MAX_POSITIONS:
            break
        if session.cooldown and not session.cooldown.is_cooled_down(sym):
            continue
        if HAS_RISK:
            cap_ok, _ = risk_gates.check_correlated_exposure(
                list(session.positions.keys()), sym)
            if not cap_ok:
                continue

        try:
            raw_htf = fetch_candles(sym, HTF_INTERVAL, 300)
            raw_ltf = fetch_candles(sym, LTF_INTERVAL, 200)
            if not raw_htf or not raw_ltf:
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

            htf_state = smc.analyze(closed_htf, market="crypto")
            htf_trend = htf_state["structure"]["trend"]
            dr = htf_state.get("dealing_range")
            if not dr:
                continue
            zone = dr.get("zone", "")

            ltf_state = smc.analyze(closed_ltf, market="crypto")
            models = ltf_state.get("entry_models", [])
            three_bs = ltf_state.get("three_bs", {})

            if not models:
                continue
            model = models[0]
            model_name = model["model"]

            # Entry criteria
            if htf_trend != "up":
                continue
            if zone != "discount":
                continue
            if not three_bs.get("all_three") or ltf_state["structure"]["trend"] != "up":
                continue
            if model_name not in ("M1_IDM_SWEEP", "M2_FIRST_OB",
                                  "M4_EXTREME_OB"):
                continue
            if btc_bearish and "BTC" not in sym.upper():
                continue
            if model_name in ("M2_FIRST_OB", "M4_EXTREME_OB"):
                if not model.get("ltf_confirmed"):
                    continue

            sl = dr["low"]
            tp = dr["high"]
            if sl >= price or tp <= price:
                continue
            sl_distance = price - sl
            if sl_distance <= 0:
                continue

            # Fee gate
            if HAS_RISK:
                fee_ok, fee_reasons = risk_gates.check_crypto_fee_gates(price, sl, tp)
                if not fee_ok:
                    continue

            # Sizing
            risk_per_trade = session.equity(current_prices) * MAX_RISK_PCT
            qty, gross = size_position(sym, price, session.cash,
                                       risk_per_trade, sl_distance)
            if qty <= 0 or gross <= 0:
                continue
            fee = round(gross * EXCHANGE_FEE_PCT, 2)
            if gross + fee > session.cash:
                continue

            # Execute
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
                "confluence": "HTF:%s|%s|%s|3B:%s" % (
                    htf_trend, zone, model_name, three_bs.get("all_three")),
            }
            if model_name not in session.model_stats:
                session.model_stats[model_name] = {"total": 0, "wins": 0, "losses": 0}
            session.model_stats[model_name]["total"] += 1
            log_order(session, order_id, now, "BUY", sym, qty, price,
                     gross, fee, sl, tp, session.positions[sym]["confluence"])
            new_positions += 1
        except Exception as exc:
            log_daemon("scan %s: %s" % (sym, exc))

    return new_positions


def _close_position(session, sym, exit_price, current_prices, reason, now):
    pos = session.positions.pop(sym)
    qty = pos["quantity"]
    gross_exit = round(qty * exit_price, 2)
    fee = round(gross_exit * EXCHANGE_FEE_PCT, 2)
    tds = round(gross_exit * TDS_RATE, 2)
    session.cash += (gross_exit - fee - tds)
    session.total_fees += fee
    session.tds_total += tds
    session.tds_withheld += tds

    pnl = round(gross_exit - pos["gross"] - fee - pos["fee"], 2)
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

    if session.cooldown:
        session.cooldown.record_sell(sym, was_loss=was_loss)

    today = _now().date().isoformat()
    session.trade_log.append({
        "pair": sym, "side": "LONG", "quantity": qty,
        "entry_price": pos["entry_price"], "exit_price": exit_price,
        "pnl": pnl, "model": pos["model"], "reason": reason,
        "taxable_gain": max(0, gross_exit - pos["gross"]),
        "entry_time": restore_time(pos["entry_time"]).isoformat(), "exit_time": now.isoformat(),
        "close_date": today,
        "duration": str(now - restore_time(pos["entry_time"])),
    })
    session.daily_pnl[today] = session.daily_pnl.get(today, 0) + pnl

    session.order_counter += 1
    order_id = "ORD-%04d" % session.order_counter
    confluence = "%s|EXIT:%s" % (pos["confluence"], reason)
    log_order(session, order_id, now, "SELL", sym, qty, exit_price,
              gross_exit, fee, 0, 0, confluence, realized_pnl=pnl)

    eq = session.equity(current_prices)
    session.peak_equity = max(session.peak_equity, eq)
    dd = 1 - (eq / session.peak_equity)
    session.max_drawdown = max(session.max_drawdown, dd)


# ------------------------------------------------------------------- main loop

def run_daemon():
    session = SessionState()
    _signal_handler.session = session
    signal.signal(signal.SIGINT, _signal_handler)

    # Try to recover from crash
    recovered = load_state(session)
    if recovered:
        log_daemon("RESUMED from saved state (day %d)" % (session.days_elapsed + 1))
    else:
        session.start_time = _now()
        log_daemon("NEW SESSION started. Initial capital: %s INR" % _fmt(INITIAL_CAPITAL))

    current_prices = dict(session.current_prices)
    cycle = 0
    last_day = _now().date()

    # Write initial daily report
    if session.days_elapsed == 0:
        write_daily_report(session, current_prices, 1, force_final=False)

    log_daemon("Daemon running. Day %d of %d. Cycle %d." % (
        session.days_elapsed + 1, TOTAL_DAYS, cycle))

    while session.running:
        cycle += 1
        try:
            now = _now()
            elapsed_days = max(0, (now - restore_time(session.start_time)).total_seconds() / DAY_DURATION_SECONDS)
            # The duration includes downtime/restarts; do not extend it silently.
            if elapsed_days >= TOTAL_DAYS:
                log_daemon("30 days elapsed. Closing only with fresh paper observations.")
                for sym in list(session.positions):
                    try:
                        now = _now()
                        cp = observed_price(fetch_candles(sym, LTF_INTERVAL, 2), LTF_INTERVAL, now)
                        current_prices[sym] = cp
                        _close_position(session, sym, cp, current_prices, "FINAL_CLOSE_30D", now)
                    except Exception as exc:
                        log_daemon("Unresolved final paper position %s: %s" % (sym, exc))
                save_state(session, current_prices)
                write_daily_report(session, current_prices, TOTAL_DAYS, force_final=True)
                break
            session.days_elapsed = int(elapsed_days)
            # Check if a new day has started
            today = _now().date()
            if today != last_day:
                # Daily report for the day that just ended
                write_daily_report(session, current_prices, max(1, session.days_elapsed), report_date=last_day)
                session.last_report_day = last_day.isoformat()
                log_daemon("DAY %d REPORT written. Starting day %d." % (
                    session.days_elapsed, session.days_elapsed + 1))
                last_day = today

            # Scan and trade
            opened = scan_and_trade(session, current_prices)
            equity = session.equity(current_prices)
            session.peak_equity = max(session.peak_equity, equity)
            dd = 1 - (equity / session.peak_equity)
            session.max_drawdown = max(session.max_drawdown, dd)

            # Persist state every cycle
            save_state(session, current_prices)

            # At a 60-second scan interval, 60 cycles approximate one hour.
            if cycle % max(1, 3600 // SCAN_INTERVAL_SECONDS) == 0:
                day_num = session.days_elapsed + 1
                write_daily_report(session, current_prices, day_num)

            kz = get_active_crypto_killzone()
            status_line = "[%s] Day %d/%d cycle %d | eq %s | pos %d | PnL %s | KZ: %s" % (
                _now().strftime("%H:%M:%S"),
                session.days_elapsed + 1, TOTAL_DAYS, cycle,
                _fmt(equity), len(session.positions),
                _fmt(session.realized_pnl), kz or "-")
            if cycle % 10 == 0:
                print(status_line)
                log_daemon(status_line)

        except KeyboardInterrupt:
            log_daemon("KeyboardInterrupt. Saving state and exiting.")
            save_state(session, current_prices)
            break
        except Exception as exc:
            log_daemon("cycle %d ERROR: %s\n%s" % (cycle, exc, traceback.format_exc()))

        # Sleep with network-retry awareness
        time.sleep(SCAN_INTERVAL_SECONDS)

    save_state(session, current_prices)
    log_daemon("Daemon exiting. Final state saved; unresolved positions remain open.")


def _signal_handler(signum, frame):
    if hasattr(_signal_handler, "session"):
        _signal_handler.session.running = False


def _fmt(v):
    if v is None:
        return "n/a"
    return "{:,.2f}".format(round(v, 2))


def main():
    ap = argparse.ArgumentParser(description="30-day autonomous crypto paper-trader")
    ap.add_argument("--reset", action="store_true", help="clear saved state and start fresh")
    args = ap.parse_args()

    if args.reset:
        for f in (SESSION_STATE, ORDERS_LOG, DAILY_REPORT, DAEMON_LOG):
            if os.path.isfile(f):
                os.remove(f)
        print("All state cleared. Starting fresh.")

    # Write master report location
    with open(MASTER_REPORT, "w", encoding="utf-8") as f:
        f.write("30-DAY CRYPTO PAPER-TRADING MONITOR\n")
        f.write("=" * 50 + "\n")
        f.write("Daily Report: %s\n" % os.path.abspath(DAILY_REPORT))
        f.write("Orders Log: %s\n" % os.path.abspath(ORDERS_LOG))
        f.write("Session State: %s\n" % os.path.abspath(SESSION_STATE))
        f.write("Daemon Log: %s\n" % os.path.abspath(DAEMON_LOG))
        f.write("\nRead daily_report.txt to see the latest day's report.\n")
        f.write("Read orders_log_30d.txt to see all orders.\n")
        f.write("Read daemon_30d.log for system logs.\n")

    # Run with auto-restart wrapper
    while True:
        try:
            log_daemon("=== DAEMON STARTED (PID %d) ===" % os.getpid())
            run_daemon()
            log_daemon("=== DAEMON EXITED NORMALLY ===")
            break
        except Exception as exc:
            log_daemon("=== DAEMON CRASHED: %s ===" % exc)
            log_daemon("Auto-restarting in 30 seconds...")
            time.sleep(30)


if __name__ == "__main__":
    main()
