"""Shared mechanics for the legacy local paper experiments, never broker execution."""
import datetime as dt
import math

from trader_india_utils import IST, interval_seconds


def now_ist():
    return dt.datetime.now(IST)


def restore_time(value):
    """Old runner timestamps were local IST without an offset."""
    stamp = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(value)
    return stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp.astimezone(IST)


def observed_price(candles, interval, now=None):
    """A recently sampled candle close is a paper observation, not an exchange tick."""
    if not candles:
        raise ValueError("no price observation")
    now = restore_time(now) if now is not None else now_ist()
    bar = candles[-1]
    stamp = restore_time(bar["timestamp"])
    age = (now - stamp).total_seconds()
    if not 0 <= age <= interval_seconds(interval) + 120:
        raise ValueError("latest price observation is stale or future-dated")
    price = float(bar["close"])
    if not math.isfinite(price) or price <= 0:
        raise ValueError("latest price observation must be positive and finite")
    return price


def observed_exit(position, price):
    """Only observations made now can trigger exits; pre-entry bar ranges cannot."""
    if price <= position["sl"]:
        return price, "SL_HIT"  # Gap beyond stop is charged at the observed worse price.
    if price >= position["tp"]:
        return position["tp"], "TP_HIT"  # Do not award a better unobserved limit fill.
    return None


def consecutive_losses(trades):
    count = 0
    for trade in reversed(trades):
        if trade.get("pnl", 0) >= 0:
            break
        count += 1
    return count


def entry_pause_reason(session, risk, prices, now=None):
    """Call after protective exits. Loss streaks pause once; drawdown stays gated."""
    now = restore_time(now) if now is not None else now_ist()
    if risk is None:
        return "risk module unavailable"
    equity = session.equity(prices)
    drawdown = max(0, 1 - equity / session.peak_equity) if session.peak_equity > 0 else 1
    ok, reasons = risk.check_session_circuit_breaker(drawdown, 0)
    if not ok:
        return "; ".join(reasons)
    until = getattr(session, "entry_pause_until", None)
    if until and now < restore_time(until):
        return "loss-streak entry pause until %s" % restore_time(until).isoformat()
    losses = consecutive_losses(session.trade_log)
    if (losses >= risk.CONSECUTIVE_LOSS_CIRCUIT_BREAKER
            and getattr(session, "loss_pause_at_count", None) != len(session.trade_log)):
        session.entry_pause_until = now + dt.timedelta(minutes=risk.CIRCUIT_BREAKER_PAUSE_MINUTES)
        session.loss_pause_at_count = len(session.trade_log)
        return "loss-streak entry pause until %s" % session.entry_pause_until.isoformat()
    return None


def cooldown_state(tracker):
    if tracker is None:
        return None
    return {"last_sell": {s: t.isoformat() for s, t in tracker.last_sell.items()},
            "consecutive_losses": tracker.consecutive_losses}


def restore_cooldown(tracker, saved):
    if tracker is not None and saved:
        tracker.last_sell = {s: restore_time(t) for s, t in saved.get("last_sell", {}).items()}
        tracker.consecutive_losses = dict(saved.get("consecutive_losses", {}))


def positive_vda_gains(trades):
    """Illustrative recorded gains only: losses cannot offset other VDA gains."""
    return sum(max(0, trade.get("taxable_gain", trade.get("pnl", 0))) for trade in trades)


def validate_saved_state(state):
    """A malformed recovery file must not silently become a fresh funded session."""
    if not isinstance(state, dict) or not {"cash", "start_time", "positions"} <= state.keys():
        raise ValueError("saved state is missing cash, start_time or positions")
    restore_time(state["start_time"])
    cash = state["cash"]
    if isinstance(cash, bool) or not math.isfinite(float(cash)) or cash < 0:
        raise ValueError("invalid saved cash balance")
    if not isinstance(state["positions"], dict) or not isinstance(state.get("trade_log", []), list):
        raise ValueError("invalid saved positions or trade history")
    for pos in state["positions"].values():
        restore_time(pos["entry_time"])
        for field in ("quantity", "entry_price", "sl", "tp"):
            value = pos[field]
            if isinstance(value, bool) or not math.isfinite(float(value)) or float(value) <= 0:
                raise ValueError("invalid saved position %s" % field)
    for field in ("realized_pnl", "total_fees", "tds_total", "tds_withheld", "peak_equity", "max_drawdown"):
        if not math.isfinite(float(state.get(field, 0))):
            raise ValueError("nonfinite saved %s" % field)
