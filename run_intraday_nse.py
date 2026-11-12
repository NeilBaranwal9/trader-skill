#!/usr/bin/env python3
"""Legacy NSE intraday paper experiment - no live broker execution.

Trades Indian equity (NSE) during market hours (09:15-15:30 IST, Mon-Fri)
using the 11-Chapter SMC Playbook engine. Separate fund from the crypto
daemon. Whole shares only (NSE/BSE sell no fractional shares).

Runs on live NSE data via Yahoo Finance (.NS suffix). Scans every 60
seconds during market hours only. Persists state for crash recovery.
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
for _p in ("trader-smc", "trader-alerts", "trader-risk"):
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

from trader_india_utils import inr, get_closed_candles as closed_market_candles
from alerts import market_status

from paper_runner_utils import (now_ist as _now, restore_time, observed_price, observed_exit,
                                entry_pause_reason, cooldown_state, restore_cooldown, positive_vda_gains, validate_saved_state)
from trader_india_utils import IST, interval_seconds, atomic_write_json

NSE_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
    "SBIN", "BHARTIARTL", "ITC", "LT", "AXISBANK",
]
INITIAL_CAPITAL = 100000.00
MAX_POSITIONS = 3
MAX_ALLOCATION_PCT = 0.25
MAX_RISK_PCT = 0.010
# Illustrative NSE cash-equity intraday charges; actual broker charges can differ.
EXCHANGE_FEE_PCT = 0.0000297
STT_PCT = 0.00025  # Sell only for intraday equity.
STAMP_PCT = 0.00003  # Buy only for intraday equity.
BROKERAGE_PCT = 0.0003
BROKERAGE_CAP = 20.0
SEBI_FEE_PCT = 0.000001
GST_PCT = 0.18
SCAN_INTERVAL_SECONDS = 60
HTF_INTERVAL = "15m"
LTF_INTERVAL = "5m"

ORDERS_LOG = os.path.join(_ROOT, "nse_orders_log.txt")
DAILY_REPORT = os.path.join(_ROOT, "nse_daily_report.txt")
SESSION_STATE = os.path.join(_ROOT, "nse_session_state.json")
DAEMON_LOG = os.path.join(_ROOT, "nse_daemon.log")
MASTER_REPORT = os.path.join(_ROOT, "NSE_REPORT_LOCATION.txt")


class SessionState:
    def __init__(self):
        self.cash = INITIAL_CAPITAL
        self.start_time = None
        self.positions = {}
        self.order_counter = 0
        self.realized_pnl = 0.0
        self.total_fees = 0.0
        self.tds_total = 0.0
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
        self.today_entry_count = 0

    def equity(self, prices):
        pos_val = sum(p["quantity"] * prices.get(s, p.get("entry_price", 0))
                      for s, p in self.positions.items())
        return self.cash + pos_val


def is_market_hours(now=None):
    return market_status(now or _now())["open"]


def estimated_fee(notional, side):
    brokerage = min(BROKERAGE_CAP, notional * BROKERAGE_PCT)
    services = brokerage + notional * (EXCHANGE_FEE_PCT + SEBI_FEE_PCT)
    statutory = notional * (STAMP_PCT if side == "buy" else STT_PCT)
    return round(services * (1 + GST_PCT) + statutory, 2)


def fetch_nse_candles(symbol, interval="5m", period="1d"):
    """Fetch NSE candles via Yahoo Finance."""
    import urllib.request
    yf_sym = symbol + ".NS"
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
           "?interval=%s&range=%s" % (yf_sym, interval, period))
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/124.0.0.0 Safari/537.36"})
    raw = urllib.request.urlopen(req, timeout=30).read().decode()
    data = json.loads(raw)
    result = data["chart"]["result"][0]
    ts = result["timestamp"]
    q = result["indicators"]["quote"][0]
    candles = []
    for i in range(len(ts)):
        values = [q.get(key, [None] * len(ts))[i] for key in ("open", "high", "low", "close")]
        if any(value is None or not math.isfinite(float(value)) or float(value) <= 0 for value in values):
            continue
        candles.append({
            "timestamp": _dt.datetime.fromtimestamp(ts[i], IST),
            "close_time": _dt.datetime.fromtimestamp(ts[i] + interval_seconds(interval), IST),
            "open": float(q["open"][i]), "high": float(q["high"][i]),
            "low": float(q["low"][i]), "close": float(q["close"][i]),
            "volume": float(q.get("volume", [0] * len(ts))[i] or 0),
        })
    return candles


def get_closed_candles(candles, interval=LTF_INTERVAL):
    return closed_market_candles(candles, interval=interval, now=_now())


def log_order(session, order_id, ts, side, sym, qty, price, gross, fee,
              sl, tp, model_info, realized_pnl=None):
    pnl_str = ("%.2f" % realized_pnl) if realized_pnl is not None else "-"
    row = ("%s | %s | %s | %s | %d | %.2f | %.2f | %.2f | %.2f | %.2f | %s | %.2f | %s\n" % (
        order_id, ts.strftime("%Y-%m-%d %H:%M:%S"), side, sym,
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


def _fmt(v):
    if v is None:
        return "n/a"
    return "{:,.2f}".format(round(v, 2))


def write_daily_report(session, current_prices, day_num, force_final=False, report_date=None):
    today = (report_date or _now().date()).isoformat()
    equity = session.equity(current_prices)
    total_trades = session.wins + session.losses
    win_rate = (session.wins / total_trades * 100) if total_trades else 0
    net_pnl = equity - INITIAL_CAPITAL

    lines = []
    lines.append("")
    lines.append("=" * 70)
    lines.append("NSE INTRADAY: DAY %d REPORT: %s%s" % (day_num, today,
                                                    " [FINAL]" if force_final else ""))
    lines.append("=" * 70)
    lines.append("Equity:           %s INR" % _fmt(equity))
    lines.append("Cash:             %s INR" % _fmt(session.cash))
    lines.append("Open Positions:   %d" % len(session.positions))
    lines.append("Net P&L:          %s INR (%+.2f%%)" % (_fmt(net_pnl), net_pnl / INITIAL_CAPITAL * 100))
    lines.append("Realized P&L:     %s INR" % _fmt(session.realized_pnl))
    lines.append("Total Fees:       %s INR" % _fmt(session.total_fees))
    lines.append("Tax: intraday equity is speculative business income; slab rate not supplied.")
    lines.append("Fees: illustrative intraday brokerage/STT/stamp/GST estimates.")
    lines.append("Paper observations only; intrabar stop/target sequencing is unobserved.")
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
            lines.append("  %s: %d shares @ Rs %s -> Rs %s (PnL %s)" % (
                sym, pos["quantity"], _fmt(pos["entry_price"]), _fmt(cp), _fmt(upnl)))
    else:
        lines.append("  (none)")
    lines.append("")
    lines.append("TODAY'S CLOSED TRADES:")
    today_trades = [t for t in session.trade_log if t.get("close_date", "") == today]
    if today_trades:
        for t in today_trades:
            lines.append("  %s: %s INR (%s)" % (t["pair"], _fmt(t["pnl"]), t.get("reason", "")))
    else:
        lines.append("  (none closed today)")
    lines.append("")
    lines.append("MODEL BREAKDOWN:")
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
            "wins": session.wins,
            "losses": session.losses,
            "peak_equity": session.peak_equity,
            "max_drawdown": session.max_drawdown,
            "model_stats": session.model_stats,
            "days_elapsed": session.days_elapsed,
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
    if not os.path.isfile(SESSION_STATE):
        return False
    try:
        with open(SESSION_STATE, encoding="utf-8") as f:
            state = json.load(f)
        validate_saved_state(state)
        session.cash = state.get("cash", INITIAL_CAPITAL)
        session.order_counter = state.get("order_counter", 0)
        session.realized_pnl = state.get("realized_pnl", 0.0)
        session.total_fees = state.get("total_fees", 0.0)
        session.wins = state.get("wins", 0)
        session.losses = state.get("losses", 0)
        session.peak_equity = state.get("peak_equity", INITIAL_CAPITAL)
        session.max_drawdown = state.get("max_drawdown", 0.0)
        session.model_stats = state.get("model_stats", {})
        session.days_elapsed = state.get("days_elapsed", 0)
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
                "confluence": pos["confluence"],
            }
        log_daemon("State loaded: cash=%s, %d positions, %d closed trades" % (
            _fmt(session.cash), len(session.positions), len(session.trade_log)))
        return True
    except Exception as e:
        log_daemon("load_state error: %s" % e)
        raise RuntimeError("saved paper state is unreadable; preserve and repair it before resuming") from e


def scan_and_trade(session, current_prices):
    """One NSE scan cycle with all SMC gates."""
    now = _now()
    new_positions = 0

    # Phase 1: Manage open positions
    for sym in list(session.positions.keys()):
        pos = session.positions[sym]
        try:
            raw = fetch_nse_candles(sym, LTF_INTERVAL, "1d")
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

            # Intraday: force-close 5 minutes before market close
            if now.time().replace(tzinfo=None) >= _dt.time(15, 25) or restore_time(pos["entry_time"]).date() < now.date():
                _close_position(session, sym, cp, current_prices, "EOD_CLOSE", now)
                continue

            # Structural CHoCH exit
            if HAS_SMC and len(closed) >= 10:
                if smc.is_structural_choch_exit(closed, entry_trend="up"):
                    _close_position(session, sym, cp, current_prices,
                                    "STRUCTURAL_CHoCH_EXIT", now)
                    continue
        except Exception as exc:
            log_daemon("position check %s: %s" % (sym, exc))

    # Phase 2: Scan for new entries (intraday only: no new entries after 14:45)
    if len(session.positions) >= MAX_POSITIONS:
        return new_positions
    if not is_market_hours(now) or now.time().replace(tzinfo=None) >= _dt.time(14, 45):
        return new_positions
    pause = entry_pause_reason(session, risk_gates if HAS_RISK else None, current_prices, now)
    if pause:
        log_daemon("NEW ENTRIES PAUSED: %s; protective exits remain active" % pause)
        return 0

    for sym in NSE_SYMBOLS:
        if sym in session.positions:
            continue
        if len(session.positions) >= MAX_POSITIONS:
            break
        if session.cooldown and not session.cooldown.is_cooled_down(sym):
            continue
        try:
            raw_htf = fetch_nse_candles(sym, HTF_INTERVAL, "5d")
            raw_ltf = fetch_nse_candles(sym, LTF_INTERVAL, "1d")
            if not raw_htf or not raw_ltf:
                continue
            closed_htf = get_closed_candles(raw_htf, interval=HTF_INTERVAL)
            closed_ltf = get_closed_candles(raw_ltf, interval=LTF_INTERVAL)
            if len(closed_htf) < 10 or len(closed_ltf) < 10:
                continue

            now = _now()
            if not is_market_hours(now) or now.time().replace(tzinfo=None) >= _dt.time(14, 45):
                return new_positions
            price = observed_price(raw_ltf, LTF_INTERVAL, now)
            observed_price(raw_htf, HTF_INTERVAL, now)
            current_prices[sym] = price

            if not HAS_SMC:
                continue

            htf_state = smc.analyze(closed_htf, market="equity")
            htf_trend = htf_state["structure"]["trend"]
            dr = htf_state.get("dealing_range")
            if not dr:
                continue
            zone = dr.get("zone", "")

            ltf_state = smc.analyze(closed_ltf, market="equity")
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

            # Compute SL/TP
            sl = dr["low"]
            tp = dr["high"]
            if sl >= price or tp <= price:
                continue
            sl_distance = price - sl
            if sl_distance <= 0:
                continue

            # Whole-share sizing
            alloc = INITIAL_CAPITAL * MAX_ALLOCATION_PCT
            risk_amount = INITIAL_CAPITAL * MAX_RISK_PCT
            raw_qty = min(alloc / price, risk_amount / sl_distance, session.cash / price)
            qty = int(math.floor(raw_qty))
            if qty <= 0:
                continue
            gross = round(qty * price, 2)
            fee = estimated_fee(gross, "buy")
            if gross + fee > session.cash:
                continue
            net_reward = qty * (tp - price) - fee - estimated_fee(qty * tp, "sell")
            net_risk = qty * (price - sl) + fee + estimated_fee(qty * sl, "sell")
            if net_risk <= 0 or net_reward / net_risk < 2:
                continue

            # Execute
            session.order_counter += 1
            order_id = "NSE-%04d" % session.order_counter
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
    fee = estimated_fee(gross_exit, "sell")
    session.cash += (gross_exit - fee)
    session.total_fees += fee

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
        "entry_time": restore_time(pos["entry_time"]).isoformat(), "exit_time": now.isoformat(),
        "close_date": today, "duration": str(now - restore_time(pos["entry_time"])),
    })
    session.daily_pnl[today] = session.daily_pnl.get(today, 0) + pnl

    session.order_counter += 1
    order_id = "NSE-%04d" % session.order_counter
    log_order(session, order_id, now, "SELL", sym, qty, exit_price,
              gross_exit, fee, 0, 0, "%s|EXIT:%s" % (pos["confluence"], reason),
              realized_pnl=pnl)

    eq = session.equity(current_prices)
    session.peak_equity = max(session.peak_equity, eq)
    dd = 1 - (eq / session.peak_equity)
    session.max_drawdown = max(session.max_drawdown, dd)


def run_daemon():
    session = SessionState()
    _signal_handler.session = session
    signal.signal(signal.SIGINT, _signal_handler)

    recovered = load_state(session)
    if recovered:
        log_daemon("RESUMED from saved state (day %d)" % (session.days_elapsed + 1))
    else:
        session.start_time = _now()
        log_daemon("NEW NSE INTRADAY SESSION. Initial capital: %s INR" % _fmt(INITIAL_CAPITAL))

    current_prices = dict(session.current_prices)
    cycle = 0
    last_day = _now().date()

    write_daily_report(session, current_prices, session.days_elapsed + 1)
    log_daemon("NSE daemon running. Day %d. Cycle %d." % (session.days_elapsed + 1, cycle))

    while session.running:
        cycle += 1
        try:
            if not is_market_hours():
                # Check if a new day started
                today = _now().date()
                if today != last_day:
                    session.days_elapsed += 1
                    write_daily_report(session, current_prices, max(1, session.days_elapsed), report_date=last_day)
                    log_daemon("DAY %d REPORT written. Starting day %d." % (
                        session.days_elapsed, session.days_elapsed + 1))
                    last_day = today
                # Print waiting status every 5 minutes
                if cycle % 5 == 0:
                    print("[%s] NSE closed. Waiting for 09:15 IST..." % _now().strftime("%H:%M:%S"))
                time.sleep(SCAN_INTERVAL_SECONDS)
                continue

            # Market is open - trade
            opened = scan_and_trade(session, current_prices)
            equity = session.equity(current_prices)
            session.peak_equity = max(session.peak_equity, equity)
            dd = 1 - (equity / session.peak_equity)
            session.max_drawdown = max(session.max_drawdown, dd)

            save_state(session, current_prices)
            if cycle % 12 == 0:
                write_daily_report(session, current_prices, session.days_elapsed + 1)

            print("[%s] cycle %d | eq %s | pos %d | PnL %s" % (
                _now().strftime("%H:%M:%S"), cycle,
                _fmt(equity), len(session.positions), _fmt(session.realized_pnl)), flush=True)

        except KeyboardInterrupt:
            log_daemon("KeyboardInterrupt. Saving state.")
            save_state(session, current_prices)
            break
        except Exception as exc:
            log_daemon("cycle %d ERROR: %s\n%s" % (cycle, exc, traceback.format_exc()))

        time.sleep(SCAN_INTERVAL_SECONDS)

    save_state(session, current_prices)
    log_daemon("NSE daemon exiting. Final state saved; unresolved positions remain open.")


def _signal_handler(signum, frame):
    if hasattr(_signal_handler, "session"):
        _signal_handler.session.running = False


def main():
    ap = argparse.ArgumentParser(description="NSE intraday paper-trader (1 lakh INR)")
    ap.add_argument("--reset", action="store_true", help="clear saved state")
    args = ap.parse_args()

    if args.reset:
        for f in (SESSION_STATE, ORDERS_LOG, DAILY_REPORT, DAEMON_LOG):
            if os.path.isfile(f):
                os.remove(f)
        print("All NSE state cleared.")

    # Write master report location
    with open(MASTER_REPORT, "w", encoding="utf-8") as f:
        f.write("NSE INTRADAY PAPER-TRADING MONITOR\n")
        f.write("=" * 50 + "\n")
        f.write("Daily Report: %s\n" % os.path.abspath(DAILY_REPORT))
        f.write("Orders Log: %s\n" % os.path.abspath(ORDERS_LOG))
        f.write("Session State: %s\n" % os.path.abspath(SESSION_STATE))
        f.write("Daemon Log: %s\n" % os.path.abspath(DAEMON_LOG))
        f.write("\nFund: 1,00,000 INR (separate from crypto fund)\n")
        f.write("Market: NSE 09:15-15:30 IST Mon-Fri\n")

    # Auto-restart wrapper
    while True:
        try:
            log_daemon("=== NSE DAEMON STARTED (PID %d) ===" % os.getpid())
            run_daemon()
            log_daemon("=== NSE DAEMON EXITED ===")
            break
        except Exception as exc:
            log_daemon("=== NSE DAEMON CRASHED: %s ===" % exc)
            log_daemon("Auto-restarting in 30 seconds...")
            time.sleep(30)


if __name__ == "__main__":
    main()
