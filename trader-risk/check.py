#!/usr/bin/env python3
"""Pre-trade risk check for trader-risk. Standard library only, no network.

Reads the proposed orders (trader/orders.json) and checks every one against
your rules (trader/config.json), your account (trader/portfolio.json) and
prices (trader/prices.json). Each order gets PASS or BLOCK with the reasons.
Orders are checked in file order as if each PASS had filled, so five buys
that are fine one by one but break the cash buffer together are caught.

    python3 check.py                       # the trader/ files, writes trader/state/risk.json
    python3 check.py --orders trader/orders.json --json
    python3 check.py --no-write            # check without recording the verdicts

What blocks an order:

  format        missing symbol or side, a notional order (NSE/BSE sell whole
                shares only: give qty), a quantity that is not a strict
                positive integer, a limit order without a limit price,
                unknown order type or validity
  product       the product is CNC (delivery); MIS (intraday leverage) needs
                "allow_intraday": true; NRML/F&O routing is unsupported
  asset         anything that is not an NSE/BSE equity symbol; options and
                crypto are off (no OCC symbols exist; a symbol with a slash
                or a derivatives suffix is blocked)
  blocked       a ticker on your "blocked" list
  size          under min_order_inr, over max_order_inr
  position      the stock would be over max_position_pct of the account
  cash          the buy would dip into your cash buffer, or need margin
  short         selling more than you hold; short-position accounting is unsupported
  circuit       a limit price outside the NSE upper/lower circuit band for
                the stock, when trader-alerts wrote the band into
                trader/prices.json
  duplicate     the same symbol and side twice in this batch, or already
                placed today (trader/state/broker.json)
  daily limit   more than max_orders_per_day orders placed today

Exit code 0 when every order passes, 1 when any order is blocked.
The verdicts go to trader/state/risk.json with a fingerprint of each order,
so trader-broker only shows an order as ready if THIS exact order passed today.
"""

import argparse
import datetime
import hashlib
import json
import math
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import indian_commas, atomic_write_json

DEFAULTS = {
    "budget": None, "currency": "INR", "exchange": "NSE",
    "cash_buffer_pct": 10, "max_position_pct": 25, "max_order_inr": 200000,
    "min_order_inr": 500, "max_orders_per_day": 10, "paper": True, "blocked": [],
    "allow_options": False, "allow_margin": False, "allow_short": False,
    "allow_intraday": False, "allow_fno": False,
}
ORDER_FIELDS = ("symbol", "exchange", "side", "qty", "product", "type",
                "time_in_force", "limit_price", "security_id", "symboltoken",
                "broker_symbol", "notional")
TYPES = {"market", "limit"}
TIFS = {"day", "ioc"}
PRODUCTS = {"CNC", "MIS", "NRML"}
TICKER = re.compile(r"^[A-Z0-9&][A-Z0-9&\-]{0,19}(-EQ)?$")
CENT = 0.005
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class RiskError(Exception):
    pass


def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise RiskError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise RiskError("%s is not valid JSON: %s" % (path, e))


def fingerprint(order):
    """Same function in trader-broker/ticket.py: the exact order that was checked."""
    core = {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _f(x):
    if isinstance(x, bool):
        return None
    try:
        value = float(x)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def config_fingerprint(cfg):
    """Bind a verdict to the actual limits, execution mode and broker."""
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def file_digest(path):
    if not path or not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _validate_config(c):
    for key in ("paper", "allow_options", "allow_margin", "allow_short",
                "allow_intraday", "allow_fno"):
        if not isinstance(c[key], bool):
            raise RiskError("config %s must be true or false" % key)
    for key in ("cash_buffer_pct", "max_position_pct"):
        val = _f(c[key])
        if val is None or not 0 <= val <= 100:
            raise RiskError("config %s must be a finite percentage from 0 to 100" % key)
    for key in ("max_order_inr", "min_order_inr", "max_orders_per_day"):
        val = _f(c[key])
        if val is None or val < 0 or (key == "max_orders_per_day" and not val.is_integer()):
            raise RiskError("config %s must be a finite nonnegative number" % key)
    if c["max_order_inr"] and float(c["min_order_inr"]) > float(c["max_order_inr"]):
        raise RiskError("min_order_inr exceeds max_order_inr")
    if not isinstance(c.get("blocked"), list):
        raise RiskError("config blocked must be a list of symbols")
    if str(c.get("currency", "INR")).upper() != "INR":
        raise RiskError("equity risk checks require INR account values")


def quote_timestamp(raw):
    if not raw:
        raise ValueError("missing source quote time")
    try:
        stamp = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        stamp = datetime.datetime.strptime(str(raw), "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
    if stamp.tzinfo is None:
        raise ValueError("source time has no timezone")
    return stamp


def quote_freshness(symbol, detail, maximum_minutes):
    """Source quote time is required; a refreshed cache does not refresh old quotes."""
    row = detail.get(symbol, {})
    raw = row.get("time") if isinstance(row, dict) else None
    try:
        stamp = quote_timestamp(raw)
        age = (datetime.datetime.now(IST) - stamp).total_seconds() / 60
        if not -1 <= age <= maximum_minutes:
            raise ValueError("source quote is stale or future-dated")
    except (TypeError, ValueError) as exc:
        return "price: %s %s; refresh a timestamped quote" % (symbol, exc)
    return None


def money(x):
    return "\u20b9" + indian_commas(float(x))


def account(cfg, portfolio, prices):
    """Starting account: cash and position values. No portfolio = a fresh
    account funded with the budget."""
    warnings = []
    if portfolio is None:
        budget = _f(cfg.get("budget"))
        if budget is None or budget <= 0:
            raise RiskError("no trader/portfolio.json and no budget in the config: "
                            "nothing to check the orders against")
        return {"cash": budget, "shares": {}, "values": {}}, warnings
    if not isinstance(portfolio, dict) or not isinstance(portfolio.get("positions", []), list):
        raise RiskError("portfolio must contain cash and a positions list")
    cash = _f(portfolio.get("cash"))
    if cash is None or cash < 0:
        raise RiskError("portfolio.json needs finite nonnegative cash; margin accounting is unsupported")
    shares, values = {}, {}
    for p in portfolio.get("positions", []):
        if not isinstance(p, dict):
            raise RiskError("each portfolio position must be an object")
        t = str(p.get("ticker") or p.get("symbol") or "").upper().removesuffix(".NS").removesuffix(".BO").removesuffix("-EQ")
        if not t:
            continue
        n = _f(p.get("shares", p.get("qty")))
        if n is None and "shares" not in p and "qty" not in p:
            lots = p.get("lots", [])
            if not isinstance(lots, list) or any(not isinstance(l, dict) or _f(l.get("shares")) is None for l in lots):
                raise RiskError("invalid lots for %s" % t)
            n = sum(_f(l.get("shares")) for l in lots)
        if n is None or n < 0 or not float(n).is_integer():
            raise RiskError("portfolio shares for %s must be finite, nonnegative whole shares" % t)
        shares[t] = shares.get(t, 0) + n
        if prices.get(t):
            values[t] = shares[t] * prices[t]
            if not math.isfinite(values[t]):
                raise RiskError("portfolio value overflows for %s" % t)
        elif n:
            raise RiskError("no current price for held symbol %s; refresh prices before checking risk" % t)
    return {"cash": cash, "shares": shares, "values": values}, warnings


def placed_today(state, today):
    """Orders recorded as placed today by trader-broker."""
    out = {}
    for i, rec in enumerate((state or {}).get("orders", [])):
        if rec.get("status") == "placed" and str(rec.get("date") or str(rec.get("at", ""))[:10]) == today:
            out[rec.get("broker_order_id") or rec.get("fingerprint") or i] = rec
    return list(out.values())


def qty_int(order):
    """A strict positive integer share count, or (None, why not). NSE and
    BSE do not sell fractional equity shares."""
    raw = order.get("qty")
    if raw is None:
        return None, "no qty"
    q = _f(raw)
    if q is None or q < 1:
        return None, "qty %r is not a positive number of shares" % raw
    if abs(q - round(q)) > 1e-9:
        return None, ("qty %r is fractional: NSE/BSE sell whole equity shares "
                      "only" % raw)
    return int(round(q)), None


def check(orders, cfg, portfolio=None, prices=None, detail=None, state=None, today=None):
    """Pure function. Returns {"results": [...], "pass": n, "block": n, "warnings": [...]}."""
    if not isinstance(orders, list) or not orders:
        raise RiskError("orders must be a nonempty list")
    if cfg is not None and not isinstance(cfg, dict):
        raise RiskError("config must be an object")
    c = dict(DEFAULTS)
    c.update(cfg or {})
    _validate_config(c)
    if prices is not None and not isinstance(prices, dict):
        raise RiskError("prices must be an object mapping symbols to prices")
    prices = {str(k).upper().removesuffix(".NS").removesuffix(".BO"): _f(v)
              for k, v in (prices or {}).items() if _f(v) is not None and _f(v) > 0}
    detail = detail or {}
    if not isinstance(detail, dict):
        raise RiskError("quote detail must be an object")
    if state is not None and (not isinstance(state, dict) or not isinstance(state.get("orders", []), list)
                              or any(not isinstance(r, dict) for r in state.get("orders", []))):
        raise RiskError("broker state must contain an orders list")
    today = today or datetime.datetime.now(IST).date().isoformat()
    acct, top_warn = account(c, portfolio, prices)
    blocked = {str(b).upper() for b in c.get("blocked") or []}
    done_today = placed_today(state, today)
    count_today = len(done_today)
    placed_keys = {(str(r.get("symbol", "")).upper(), r.get("side")) for r in done_today}
    seen = set()
    results = []
    if not c.get("paper", True):
        top_warn.append("LIVE account (\"paper\": false): these orders use real money")

    for i, o in enumerate(orders, 1):
        if not isinstance(o, dict):
            results.append({"index": i, "symbol": "", "exchange": "", "side": "",
                            "amount": "?", "product": "", "value_inr": None,
                            "fingerprint": None, "verdict": "BLOCK",
                            "reasons": ["format: each order must be an object"], "warnings": []})
            continue
        reasons, warns = [], []
        quote_expiry = None
        if any(r.get("fill_complete") is False for r in done_today):
            reasons.append("account: a previously placed order has unconfirmed fills; reconcile it before checking further orders")
        sym = str(o.get("symbol") or "").strip().upper().removesuffix("-EQ")
        exchange = str(o.get("exchange", "NSE")).strip().upper()
        side = str(o.get("side", "")).strip().lower()
        typ = str(o.get("type", "market")).strip().lower()
        tif = str(o.get("time_in_force", "day")).strip().lower()
        product = str(o.get("product", "CNC")).strip().upper()
        qty, notional = o.get("qty"), o.get("notional")
        value = None

        if not sym:
            reasons.append("format: no symbol")
        if side not in ("buy", "sell"):
            reasons.append("format: side must be buy or sell, got %r" % o.get("side"))
        if exchange not in ("NSE", "BSE"):
            reasons.append("format: exchange must be NSE or BSE, got %r" % exchange)
        if notional is not None:
            reasons.append("format: notional orders are off: NSE/BSE sell whole "
                           "equity shares only, give qty")
        else:
            q, why = qty_int(o)
            if why:
                reasons.append("format: %s" % why)
                q = None
        if typ not in TYPES:
            reasons.append("format: unknown order type %r (market or limit)" % typ)
        if tif not in TIFS:
            reasons.append("format: unknown time_in_force %r (day or ioc)" % tif)
        limit_price = _f(o.get("limit_price"))
        if typ == "limit" and (limit_price is None or limit_price <= 0):
            reasons.append("format: a limit order needs a limit_price that is finite and positive")
        if typ == "market" and o.get("limit_price") is not None:
            warns.append("a market order ignores its limit_price")
        if product not in PRODUCTS:
            reasons.append("format: unknown product %r (CNC delivery, MIS intraday, "
                           "NRML F&O)" % product)
        elif product == "MIS" and not c.get("allow_intraday"):
            reasons.append("product: MIS is intraday leverage; \"allow_intraday\" is off")
        elif product == "NRML":
            reasons.append("product: NRML is a derivatives product; NSE/BSE equity tickets cannot route F&O orders")

        if sym and ("/" in sym or not TICKER.match(sym)):
            reasons.append("asset: %s does not look like an NSE/BSE equity symbol; "
                           "this pack trades listed shares only" % sym)

        if sym in blocked:
            reasons.append("blocked: %s is on your blocked list" % sym)

        ref = None
        if typ == "limit":
            ref = _f(o.get("limit_price"))
        if ref is None:
            ref = prices.get(sym)
        band = detail.get(sym) or {}
        if not isinstance(band, dict):
            band = {}
        if not c.get("paper", True):
            maximum_age = _f(c.get("max_quote_age_minutes", 20))
            if maximum_age is None or maximum_age <= 0:
                raise RiskError("max_quote_age_minutes must be finite and positive")
            for priced_symbol in sorted(set(acct["shares"]) | {sym}):
                stale = quote_freshness(priced_symbol, detail, maximum_age)
                if stale:
                    reasons.append(stale)
                else:
                    expiry = quote_timestamp(detail[priced_symbol]["time"]) + datetime.timedelta(minutes=maximum_age)
                    quote_expiry = min(quote_expiry, expiry) if quote_expiry else expiry
        if typ == "limit" and ref is not None and (band.get("circuit_upper") is not None or band.get("circuit_lower") is not None):
            lo = _f(band.get("circuit_lower"))
            hi = _f(band.get("circuit_upper"))
            if (lo is not None and ref < lo - CENT) or (hi is not None and ref > hi + CENT):
                reasons.append("circuit: limit price %s is outside %s's circuit band "
                               "%s to %s" % (money(ref), sym, money(lo) if lo is not None else "unknown", money(hi) if hi is not None else "unknown"))
        if notional is None and qty is not None and _f(qty) is not None and prices.get(sym):
            # A limit buy can spend the full limit. A limit sell can fill at
            # its limit; do not assume a better quote is guaranteed proceeds.
            execution_price = limit_price if typ == "limit" and limit_price is not None and limit_price > 0 else prices[sym]
            value = _f(qty) * execution_price
            if not math.isfinite(value):
                value = None
                reasons.append("size: order value overflows the supported numeric range")
        elif notional is None and qty is None:
            reasons.append("price: no qty on the order")
        if value is None and (notional is None) and qty is not None and not prices.get(sym):
            reasons.append("price: no price for %s to size a %s-share order; refresh "
                           "trader/prices.json (trader-alerts: alerts.py quote %s --write)"
                           % (sym, qty, sym))

        if value is not None:
            if value < float(c.get("min_order_inr") or 0) - CENT:
                reasons.append("size: %s is under your %s minimum order"
                               % (money(value), money(c["min_order_inr"])))
            if c.get("max_order_inr") and value > float(c["max_order_inr"]) + CENT:
                reasons.append("size: %s is over your %s max order"
                               % (money(value), money(c["max_order_inr"])))

        cash = acct["cash"]
        held = acct["shares"].get(sym, 0.0)
        held_value = acct["values"].get(sym, 0.0)
        total = cash + sum(acct["values"].values())
        if not math.isfinite(total):
            raise RiskError("account value overflows the supported numeric range")
        buffer_inr = total * float(c.get("cash_buffer_pct") or 0) / 100.0
        if value is not None and side == "buy":
            after_cash = cash - value
            pos_after = (held + (_f(qty) or 0)) * prices[sym]
            total_after = total - held_value - value + pos_after
            buffer_inr = total_after * float(c["cash_buffer_pct"]) / 100.0
            if after_cash < -CENT:
                reasons.append("cash: needs %s but only %s cash; that would be margin "
                              "(borrowed money), which this portfolio ledger cannot represent" % (money(value), money(cash)))
            elif after_cash < buffer_inr - CENT:
                reasons.append("cash: leaves %s cash, under your %s%% buffer of %s"
                               % (money(max(after_cash, 0)), _pct(c["cash_buffer_pct"]),
                                  money(buffer_inr)))
            limit = total_after * float(c["max_position_pct"]) / 100.0
            if total_after <= 0 or pos_after > limit + CENT:
                reasons.append("position: %s would be %s, %.1f%% of the %s account, "
                               "over your %s%% cap"
                               % (sym, money(pos_after), 100.0 * pos_after / total_after if total_after > 0 else 0,
                                  money(total_after), _pct(c["max_position_pct"])))
        if side == "sell" and sym:
            q, _ = qty_int(o) if notional is None else (None, None)
            if q is not None:
                over = q > held + 1e-9
            elif value is not None:
                over = value > held_value + CENT
            else:
                over = held <= 0
            if over:
                reasons.append("short: selling more %s than you hold (%s shares); "
                               "short-position accounting is unsupported, including MIS" % (sym, _num(held)))

        key = (sym, side)
        if key in seen:
            reasons.append("duplicate: a second %s %s in this batch" % (side, sym))
        if key in placed_keys:
            reasons.append("duplicate: a %s %s was already placed today" % (side, sym))
        passed_so_far = sum(1 for r in results if r["verdict"] == "PASS")
        cap_n = int(c.get("max_orders_per_day") or 0)
        if cap_n and count_today + passed_so_far >= cap_n:
            reasons.append("daily limit: %d placed today plus %d passed earlier in "
                           "this batch, your limit is %d a day"
                           % (count_today, passed_so_far, cap_n))
        seen.add(key)

        verdict = "BLOCK" if reasons else "PASS"
        if verdict == "PASS" and value is not None and side == "buy":
            acct["cash"] -= value
            acct["shares"][sym] = held + (_f(qty) or 0)
            acct["values"][sym] = acct["shares"][sym] * prices[sym]
        elif verdict == "PASS" and value is not None and side == "sell":
            acct["cash"] += value
            if qty is not None:
                acct["shares"][sym] = held - (_f(qty) or 0)
                acct["values"][sym] = acct["shares"][sym] * prices[sym]
        results.append({
            "index": i, "symbol": sym, "exchange": exchange, "side": side,
            "amount": ("%s shares" % qty) if qty is not None else "?",
            "product": product,
            "value_inr": round(value, 2) if value is not None else None,
            "fingerprint": fingerprint(o), "verdict": verdict,
            "reasons": reasons, "warnings": warns,
            "requires_filled": [r["fingerprint"] for r in results if r["verdict"] == "PASS"],
            "quotes_expire_at": quote_expiry.isoformat() if quote_expiry else None,
        })

    return {
        "date": today,
        "paper": bool(c.get("paper", True)),
        "config_fingerprint": config_fingerprint(cfg or {}),
        "results": results,
        "pass": sum(1 for r in results if r["verdict"] == "PASS"),
        "block": sum(1 for r in results if r["verdict"] == "BLOCK"),
        "warnings": top_warn,
        "cash_after": round(acct["cash"], 2),
    }


def _pct(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x)


def _num(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.4f" % x).rstrip("0")


def report(res):
    lines = []
    for w in res["warnings"]:
        lines.append("WARNING: " + w)
    if res["warnings"]:
        lines.append("")
    for r in res["results"]:
        lines.append("%-5s #%d %s %s %s" % (r["verdict"], r["index"], r["side"],
                                            r["symbol"], r["amount"]))
        for x in r["reasons"]:
            lines.append("        - " + x)
        for x in r["warnings"]:
            lines.append("        ~ " + x)
    lines.append("")
    lines.append("%d passed, %d blocked. Cash after the passed orders: %s (%s account)."
                 % (res["pass"], res["block"], money(res["cash_after"]),
                    "paper" if res["paper"] else "LIVE"))
    if res["block"]:
        lines.append("Blocked orders do not go to the broker. Fix the order or your "
                     "rules, then check again.")
    else:
        lines.append("Every order passed. trader-broker still asks you yes or no for "
                     "each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


# ================================================================ CRYPTO MODE RISK GATES

CRYPTO_TAKER_FEE = 0.001
CRYPTO_ROUND_TRIP_FEE = 0.002
MIN_STOP_DISTANCE_PCT = 0.006
MIN_NET_RR = 2.0
MIN_TP_PCT = 0.012
COOLDOWN_MINUTES = 30
EXTENDED_COOLDOWN_MINUTES = 60
MAX_ALT_POSITIONS = 2
MAX_BTC_POSITIONS = 1
MAX_CRYPTO_POSITIONS = 3
MAX_CRYPTO_ALLOCATION_PCT = 0.20
MAX_CRYPTO_RISK_PCT = 0.010
SESSION_DRAWDOWN_CIRCUIT_BREAKER = 0.025
CONSECUTIVE_LOSS_CIRCUIT_BREAKER = 4
CIRCUIT_BREAKER_PAUSE_MINUTES = 60
BREAKEVEN_RATCHET_R_MULTIPLE = 1.0
BREAKEVEN_FEE_BUFFER = 1.0025


class CooldownTracker:
    """Per-symbol sell cooldown: 30 minutes after any sell, 60 minutes
    after 2 consecutive losses. Prevents same-cycle/next-cycle rebuy churn."""

    def __init__(self):
        self.last_sell = {}
        self.consecutive_losses = {}

    def record_sell(self, symbol, was_loss):
        self.last_sell[symbol] = datetime.datetime.now(IST)
        if was_loss:
            self.consecutive_losses[symbol] = self.consecutive_losses.get(symbol, 0) + 1
        else:
            self.consecutive_losses[symbol] = 0

    def is_cooled_down(self, symbol):
        last = self.last_sell.get(symbol)
        if last is None:
            return True
        last = last.replace(tzinfo=IST) if last.tzinfo is None else last
        minutes = (datetime.datetime.now(IST) - last).total_seconds() / 60
        losses = self.consecutive_losses.get(symbol, 0)
        required = (EXTENDED_COOLDOWN_MINUTES if losses >= 2 else COOLDOWN_MINUTES)
        return minutes >= required

    def minutes_remaining(self, symbol):
        last = self.last_sell.get(symbol)
        if last is None:
            return 0
        last = last.replace(tzinfo=IST) if last.tzinfo is None else last
        minutes = (datetime.datetime.now(IST) - last).total_seconds() / 60
        losses = self.consecutive_losses.get(symbol, 0)
        required = (EXTENDED_COOLDOWN_MINUTES if losses >= 2 else COOLDOWN_MINUTES)
        return max(0, required - minutes)


def check_crypto_fee_gates(entry_price, sl_price, tp_price):
    """Fee-aware minimum R:R and stop distance gate for crypto.
    Returns (passed, reasons). Rejects if:
    - stop distance < 0.60% (noise wicks it out)
    - net R:R after 0.20% round-trip fees < 2.0
    - TP target < 1.20% (doesn't clear fees)"""
    reasons = []
    if any(_f(v) is None or _f(v) <= 0 for v in (entry_price, sl_price, tp_price)):
        return False, ["invalid price levels"]
    entry_price, sl_price, tp_price = map(float, (entry_price, sl_price, tp_price))
    if not (sl_price < entry_price < tp_price or tp_price < entry_price < sl_price):
        return False, ["stop and target must be on opposite sides of entry"]

    stop_distance = abs(entry_price - sl_price)
    stop_pct = stop_distance / entry_price
    if stop_pct < MIN_STOP_DISTANCE_PCT:
        reasons.append("stop distance %.3f%% < %.2f%% minimum (noise protection)" % (
            stop_pct * 100, MIN_STOP_DISTANCE_PCT * 100))

    reward_distance = abs(tp_price - entry_price)
    tp_pct = reward_distance / entry_price
    if tp_pct < MIN_TP_PCT:
        reasons.append("TP target %.3f%% < %.2f%% minimum (fee protection)" % (
            tp_pct * 100, MIN_TP_PCT * 100))

    net_profit = reward_distance - (entry_price * CRYPTO_ROUND_TRIP_FEE)
    net_loss = stop_distance + (entry_price * CRYPTO_ROUND_TRIP_FEE)
    if net_loss > 0:
        net_rr = net_profit / net_loss
        if net_rr < MIN_NET_RR:
            reasons.append("net R:R %.2f < %.1f after 0.20%% round-trip fees" % (
                net_rr, MIN_NET_RR))
    else:
        reasons.append("net loss is zero or negative")

    return len(reasons) == 0, reasons


def check_correlated_exposure(open_positions, new_symbol):
    """Max 2 concurrent altcoin positions + 1 BTC (3 total).
    Returns (passed, reason)."""
    btc_count = sum(1 for s in open_positions if "BTC" in s.upper())
    alt_count = sum(1 for s in open_positions if "BTC" not in s.upper())

    if len(open_positions) >= MAX_CRYPTO_POSITIONS:
        return False, "max %d concurrent crypto positions" % MAX_CRYPTO_POSITIONS
    if "BTC" in new_symbol.upper():
        if btc_count >= MAX_BTC_POSITIONS:
            return False, "max %d BTC position(s)" % MAX_BTC_POSITIONS
    else:
        if alt_count >= MAX_ALT_POSITIONS:
            return False, "max %d concurrent altcoin positions (correlation cap)" % MAX_ALT_POSITIONS
    return True, ""


def check_session_circuit_breaker(session_drawdown_pct, consecutive_losses):
    """Pause new entries if drawdown >= 2.5% or 4 consecutive losses."""
    reasons = []
    if (_f(session_drawdown_pct) is None or _f(consecutive_losses) is None
            or _f(session_drawdown_pct) < 0 or _f(consecutive_losses) < 0
            or not _f(consecutive_losses).is_integer()):
        return False, ["invalid session drawdown or loss count"]
    if session_drawdown_pct >= SESSION_DRAWDOWN_CIRCUIT_BREAKER:
        reasons.append("session drawdown %.2f%% >= %.1f%% circuit breaker" % (
            session_drawdown_pct * 100, SESSION_DRAWDOWN_CIRCUIT_BREAKER * 100))
    if consecutive_losses >= CONSECUTIVE_LOSS_CIRCUIT_BREAKER:
        reasons.append("%d consecutive losses >= %d circuit breaker" % (
            consecutive_losses, CONSECUTIVE_LOSS_CIRCUIT_BREAKER))
    return len(reasons) == 0, reasons


def compute_breakeven_ratchet(entry_price, current_price, current_sl, direction="long"):
    """Once +1.0R profit is reached (net of fees), move SL to breakeven+fees.
    Returns (new_sl, ratcheted) or (current_sl, False)."""
    risk = abs(entry_price - current_sl)
    if risk <= 0:
        return current_sl, False
    if direction == "long":
        profit = current_price - entry_price
        if profit >= risk * BREAKEVEN_RATCHET_R_MULTIPLE:
            new_sl = entry_price * BREAKEVEN_FEE_BUFFER
            if new_sl > current_sl:
                return round(new_sl, 2), True
    else:
        profit = entry_price - current_price
        if profit >= risk * BREAKEVEN_RATCHET_R_MULTIPLE:
            new_sl = entry_price / BREAKEVEN_FEE_BUFFER
            if new_sl < current_sl:
                return round(new_sl, 2), True
    return current_sl, False


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check proposed orders against your "
                                             "limits (trader-risk).")
    ap.add_argument("--orders", default="trader/orders.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json",
                    help="your account; if missing, a fresh account funded with the budget")
    ap.add_argument("--prices", default="trader/prices.json")
    ap.add_argument("--state", default="trader/state/broker.json",
                    help="what trader-broker placed today")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--out", default="trader/state/risk.json", help="where the verdicts are recorded")
    ap.add_argument("--no-write", action="store_true", help="do not record the verdicts")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        doc = read_json(a.orders, "orders file (run trader-budget or trader-rebalance first)")
        orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
        if not isinstance(orders, list) or not orders:
            raise RiskError("no orders in %s" % a.orders)
        cfg = read_json(a.config, "config", required=False) or {}
        portfolio = read_json(a.portfolio, "portfolio", required=False)
        pdoc = read_json(a.prices, "prices", required=False) or {}
        prices = pdoc.get("prices", pdoc) if isinstance(pdoc, dict) else {}
        detail = pdoc.get("detail", {}) if isinstance(pdoc, dict) else {}
        state = read_json(a.state, "broker state", required=False)
        res = check(orders, cfg, portfolio, prices, detail, state, a.today)
        if pdoc.get("as_of"):
            res["prices_as_of"] = pdoc["as_of"]
        if not a.no_write:
            d = os.path.dirname(a.out)
            if d:
                os.makedirs(d, exist_ok=True)
            rec = dict(res)
            rec["checked_at"] = datetime.datetime.now(IST).replace(microsecond=0).isoformat()
            rec["orders_file"] = a.orders
            rec["inputs"] = {key: {"path": os.path.abspath(path), "sha256": file_digest(path)}
                             for key, path in (("portfolio", a.portfolio), ("prices", a.prices))}
            atomic_write_json(a.out, rec)
    except (RiskError, ValueError, TypeError, OSError) as e:
        print("check.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2) if a.json else report(res))
    return 1 if res["block"] else 0


if __name__ == "__main__":
    sys.exit(main())
