#!/usr/bin/env python3
"""Position sizing for trader-budget. Standard library only, no network.

Turns target weights (the portfolio you want to copy) and your rules
(budget, cash buffer, a cap on any one stock, a minimum order) into rupee
amounts per stock, then into proposed orders in whole shares only: NSE and
BSE do not sell fractional equity shares, so every quantity is a strict
positive integer. It never places anything: it writes proposals to
trader/orders.json, which trader-risk checks and trader-broker shows you
one by one.

    python3 size.py                                  # trader/targets.json + trader/config.json
    python3 size.py --budget 500000 --write          # write trader/orders.json
    python3 size.py --weights RELIANCE=30.67,TCS=23.85
    python3 size.py --prices trader/prices.json

How the money is split:

  1. cash buffer   budget x cash_buffer_pct stays in cash, never invested
  2. weights       renormalised to 100 over the stocks you keep (blocked
                   tickers are dropped first; --top N keeps the N biggest)
  3. cap           no stock gets more than max_position_pct of the budget;
                   anything over the cap is shared out to the others by
                   weight, again and again until nobody is over
  4. whole shares  every stock gets floor(its slice / price) shares, then
                   the leftover cash buys one more share at a time for the
                   stock furthest below its slice
  5. min order     a slice under min_order_inr is dropped and its weight
                   shared out, so you never place a token order

Money that cannot be invested (every stock at its cap, or share prices
that do not divide the slice evenly) is reported as "left idle", never
hidden. Fractional-share sizing is gone: whole shares only, by exchange
rule, always, for every equity order this pack writes.
"""

import argparse
import datetime
import json
import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import indian_commas, nse_symbol, atomic_write_json

DEFAULTS = {
    "budget": None,
    "currency": "INR",
    "exchange": "NSE",
    "cash_buffer_pct": 10,
    "max_position_pct": 25,
    "max_order_inr": 200000,
    "min_order_inr": 500,
    "whole_shares_only": True,
    "broker": "zerodha",
    "paper": True,
    "blocked": [],
    "allow_options": False,
    "allow_intraday": False,
    "allow_fno": False,
}
EPS = 1e-9


class SizeError(Exception):
    pass


def _number(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise SizeError("%s must be a finite number" % name)
    if isinstance(value, bool) or not math.isfinite(number):
        raise SizeError("%s must be a finite number" % name)
    return number


# ---------------------------------------------------------------- inputs

def read_json(path, what):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise SizeError("no %s at %s" % (what, path))
    except json.JSONDecodeError as e:
        raise SizeError("%s is not valid JSON: %s" % (path, e))


def load_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        cfg.update(read_json(path, "config"))
    return cfg


def parse_weights(data):
    """Accept targets.json, a {ticker: weight} dict or a list of rows.

    Returns [{"ticker", "name", "weight"}] with weight as a float."""
    if isinstance(data, dict) and "weights" in data:
        data = data["weights"]
    rows = []
    if isinstance(data, dict):
        for t, w in data.items():
            rows.append({"ticker": t, "name": "", "weight": w})
    elif isinstance(data, list):
        for i, r in enumerate(data):
            if not isinstance(r, dict):
                raise SizeError("weights[%d] is not an object" % i)
            t = r.get("ticker") or r.get("symbol")
            w = r.get("weight", r.get("weight_pct", r.get("pct")))
            if not t or w is None:
                raise SizeError("weights[%d] needs a ticker and a weight" % i)
            rows.append({"ticker": t, "name": r.get("name", ""), "weight": w})
    else:
        raise SizeError("weights must be a list or an object")
    out = []
    for r in rows:
        w = _number(r["weight"], "weight for %s" % r["ticker"])
        ticker = nse_symbol(r["ticker"])
        if not ticker:
            raise SizeError("each weight needs a nonempty ticker")
        out.append({"ticker": ticker, "name": r["name"] or "",
                    "weight": w})
    return out


def weights_from_arg(text):
    """RELIANCE=30.67,TCS=23.85 -> {ticker: weight}"""
    out = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise SizeError("--weights wants TICKER=WEIGHT pairs, got %r" % part)
        t, w = part.split("=", 1)
        out[t.strip().upper()] = w.strip()
    return out


def load_prices(path):
    if not path:
        return {}
    data = read_json(path, "prices")
    prices = data.get("prices", data) if isinstance(data, dict) else {}
    out = {}
    for t, p in prices.items():
        try:
            out[str(t).upper().replace(".NS", "").replace(".BO", "").replace("-EQ", "")] = float(p)
        except (TypeError, ValueError):
            continue
    return out


# ---------------------------------------------------------------- the maths

def normalise(rows, blocked=(), top=None):
    """Drop blocked and non-positive weights, keep the top N, renormalise to 100."""
    blocked = {nse_symbol(b) for b in (blocked or [])}
    if top is not None and (isinstance(top, bool) or not isinstance(top, int) or top < 1):
        raise SizeError("top must be a positive integer")
    dropped, keep, seen = [], [], set()
    for r in rows:
        if r["ticker"] in seen:
            raise SizeError("%s is listed twice in the weights" % r["ticker"])
        seen.add(r["ticker"])
        if r["ticker"] in blocked:
            dropped.append({"ticker": r["ticker"], "reason": "on your blocked list"})
        elif r["weight"] <= 0:
            dropped.append({"ticker": r["ticker"], "reason": "weight is zero or negative"})
        else:
            keep.append(dict(r))
    keep.sort(key=lambda r: -r["weight"])
    if top:
        for r in keep[top:]:
            dropped.append({"ticker": r["ticker"], "reason": "outside the top %d" % top})
        keep = keep[:top]
    total = sum(r["weight"] for r in keep)
    for r in keep:
        r["source_weight"] = r["weight"]
        r["weight"] = 100.0 * r["weight"] / total if total else 0.0
    return keep, dropped


def allocate(rows, investable, cap):
    """Exact (unrounded) rupees per ticker with the cap enforced.

    Proportional to weight; any stock over the cap is pinned at the cap and
    the rest of the money is shared over the others, repeated until no
    stock is over. Returns ({ticker: rupees}, set of capped tickers)."""
    alloc, capped = {}, set()
    active = [r for r in rows]
    money = investable
    while active:
        wsum = sum(r["weight"] for r in active)
        trial = {r["ticker"]: money * r["weight"] / wsum for r in active}
        over = [r for r in active if trial[r["ticker"]] > cap + EPS]
        if not over:
            alloc.update(trial)
            break
        for r in over:
            alloc[r["ticker"]] = cap
            capped.add(r["ticker"])
            money -= cap
        active = [r for r in active if r["ticker"] not in capped]
        if money <= EPS:
            for r in active:
                alloc[r["ticker"]] = 0.0
            break
    return alloc, capped


def round_to_rupees(exact, capped, order, cap):
    """Round each slice to whole rupees and keep the total; the rounding
    rupee goes to the biggest stock that is not capped."""
    cap_u = int(math.floor(cap + EPS))
    total_u = int(math.floor(sum(exact.values()) + EPS))
    out = {}
    for t, v in exact.items():
        out[t] = cap_u if t in capped else int(math.floor(v + 0.5 + EPS))
    diff = total_u - sum(out.values())
    takers = [t for t in order if t not in capped]
    guard = 0
    while diff != 0 and takers and guard < 100000:
        moved = False
        for t in takers:
            if diff == 0:
                break
            if diff > 0 and out[t] + 1 <= cap_u:
                out[t] += 1
                diff -= 1
                moved = True
            elif diff < 0 and out[t] > 0:
                out[t] -= 1
                diff += 1
                moved = True
        if not moved:
            break
        guard += 1
    return {t: float(u) for t, u in out.items()}


def whole_shares(rupees, prices, order, cap, money, market="equity"):
    """Whole integer shares only (equity): floor each slice, then buy one
    more share at a time for the stock furthest below its slice.
    Crypto: fractional lot precision by coin price tier."""
    step_map = {}
    for t in order:
        if market == "crypto":
            step_map[t] = _crypto_step_size(prices[t])
        else:
            step_map[t] = 1

    shares = {}
    for t in order:
        step = step_map[t]
        if market == "crypto":
            shares[t] = math.floor(rupees[t] / prices[t] / step) * step if rupees[t] > 0 else 0
            shares[t] = round(shares[t], 6)
        else:
            shares[t] = int(math.floor(rupees[t] / prices[t] + EPS)) if rupees[t] > 0 else 0

    spent = sum(shares[t] * prices[t] for t in order)
    left = money - spent
    while True:
        best, gap = None, None
        for t in order:
            p = prices[t]
            step = step_map[t]
            next_qty = shares[t] + step
            if p * step > left + EPS or next_qty * p > cap + EPS:
                continue
            g = rupees[t] - shares[t] * p
            if best is None or g > gap + EPS:
                best, gap = t, g
        if best is None:
            break
        shares[best] += step_map[best]
        if market == "crypto":
            shares[best] = round(shares[best], 6)
        left -= prices[best] * step_map[best]
    return shares


def _crypto_step_size(price):
    """Step-size precision for crypto lot sizing by coin price tier."""
    if price < 500:
        return 1
    elif price < 10000:
        return 0.01
    elif price < 200000:
        return 0.001
    else:
        return 0.0001


def size(rows, cfg, budget=None, prices=None, top=None, market="equity"):
    """Pure function: weights + rules -> the full sizing result (a dict).

    market == 'equity': whole shares only (NSE/BSE do not sell fractional
    equity shares).
    market == 'crypto': fractional lot precision by coin price tier
    (1 whole unit < 500 INR, 0.01 for 500-10,000, 0.001 for 10,000-200,000,
    0.0001 for > 200,000 like BTC-INR and ETH-INR)."""
    if market not in ("equity", "crypto"):
        raise SizeError("market must be equity or crypto")
    budget = _number(budget if budget is not None else (cfg.get("budget") or 0), "budget")
    if budget <= 0:
        raise SizeError("no budget: pass --budget or set \"budget\" in trader/config.json")
    buf_pct = _number(cfg.get("cash_buffer_pct", 10), "cash_buffer_pct")
    cap_pct = _number(cfg.get("max_position_pct", 25), "max_position_pct")
    min_order = _number(cfg.get("min_order_inr", 500), "min_order_inr")
    max_order = _number(cfg.get("max_order_inr", 200000), "max_order_inr")
    if min_order < 0 or max_order < 0 or (max_order and min_order > max_order):
        raise SizeError("order limits must be nonnegative, with minimum no greater than maximum")
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")
    if not 0 < cap_pct <= 100:
        raise SizeError("max_position_pct must be above 0 and at most 100")
    if market == "equity" and cfg.get("fractional"):
        raise SizeError("\"fractional\": true is not allowed: NSE/BSE sell whole "
                        "equity shares only (remove the key or set it to false)")
    prices = {nse_symbol(t): _number(p, "price for %s" % t)
              for t, p in (prices or {}).items()}
    if any(p <= 0 for p in prices.values()):
        raise SizeError("prices must be positive")

    rows = parse_weights(rows)

    keep, dropped = normalise(rows, cfg.get("blocked"), top)
    if not keep:
        raise SizeError("nothing to size: no weights left after the blocked list")

    cash_buffer = round(budget * buf_pct / 100.0, 2)
    investable = round(budget - cash_buffer, 2)
    cap = round(budget * cap_pct / 100.0, 2)
    allocation_cap = min(cap, max_order) if max_order else cap

    missing = [r["ticker"] for r in keep if not prices.get(r["ticker"])]
    if missing:
        raise SizeError("whole shares need a price for: %s (refresh trader/prices.json, "
                        "e.g. trader-alerts: alerts.py quote %s --write)"
                        % (", ".join(missing), " ".join(missing)))

    while True:
        live = [dict(r) for r in keep]
        tot = sum(r["source_weight"] for r in live)
        for r in live:
            r["weight"] = 100.0 * r["source_weight"] / tot
        exact, capped = allocate(live, investable, allocation_cap)
        order = [r["ticker"] for r in sorted(live, key=lambda r: -exact[r["ticker"]])]
        rupees = round_to_rupees(exact, capped, order, allocation_cap)
        shares = whole_shares(rupees, prices, order, allocation_cap, sum(rupees.values()), market=market)
        rupees = {t: round(shares[t] * prices[t], 2) for t in order}
        small = [r for r in live if rupees[r["ticker"]] < min_order - EPS]
        if not small:
            break
        worst = min(small, key=lambda r: (r["source_weight"], r["ticker"]))
        if shares[worst["ticker"]] == 0:
            reason = ("one share costs %s, more than its slice; it cannot be bought "
                      "in whole shares" % money(prices[worst["ticker"]]))
        else:
            reason = "its slice (%s) is under your %s minimum order" % (
                money(rupees[worst["ticker"]]), money(min_order))
        dropped.append({"ticker": worst["ticker"], "reason": reason})
        keep = [r for r in keep if r["ticker"] != worst["ticker"]]
        if not keep:
            raise SizeError("every slice is under your minimum order; raise the budget "
                            "or hold fewer stocks")

    positions = []
    for r in sorted(live, key=lambda r: -r["weight"]):
        t = r["ticker"]
        positions.append({"ticker": t, "name": r["name"], "weight": round(r["weight"], 2),
                          "source_weight": r["source_weight"], "inr": rupees[t],
                          "capped": t in capped, "price": prices[t],
                          "shares": shares[t]})
    invested = round(sum(p["inr"] for p in positions), 2)
    return {
        "budget": budget, "currency": "INR", "exchange": cfg.get("exchange", "NSE"),
        "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer,
        "investable": investable, "max_position_pct": cap_pct, "cap": cap,
        "min_order_inr": min_order, "max_order_inr": max_order,
        "allocation_cap": allocation_cap, "whole_shares": market == "equity",
        "positions": positions, "invested": invested,
        "idle": round(investable - invested, 2), "dropped": dropped,
    }


# ---------------------------------------------------------------- orders

def orders_from(result, source="", market="equity"):
    """Proposed buy orders, one per position, in the Indian broker proposal
    shape: symbol, exchange, side, an integer qty (equity) or fractional
    qty (crypto), product CNC (delivery), order type and validity."""
    out = []
    for p in result["positions"]:
        if p["inr"] <= 0:
            continue
        why = "%.2f%% of the stock sleeve" % p["weight"]
        if source:
            why = "%s, copying %s" % (why, source)
        if p["capped"]:
            if result.get("allocation_cap", result["cap"]) < result["cap"]:
                why += "; capped at the %s maximum order" % money(result["allocation_cap"])
            else:
                why += "; capped at %s%% of the %s budget" % (
                    _num(result["max_position_pct"]), money(result["budget"]))
        if market == "crypto":
            qty_str = ("%.6f" % p["shares"]).rstrip("0").rstrip(".")
        else:
            qty_str = str(int(p["shares"]))
        out.append({"symbol": p["ticker"], "exchange": result["exchange"],
                    "side": "buy", "qty": qty_str, "product": "CNC",
                    "type": "market", "time_in_force": "day", "why": why})
    return out


def write_orders(path, orders, result, cfg, source=""):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    doc = {
        "created_by": "trader-budget",
        "created_at": datetime.datetime.now().replace(microsecond=0).isoformat(),
        "status": "proposed",
        "paper": bool(cfg.get("paper", True)),
        "note": ("Proposals only. Nothing is placed until trader-risk passes each order "
                 "and you say yes to it in the chat."),
        "source": source,
        "orders": orders,
    }
    atomic_write_json(path, doc)


# ---------------------------------------------------------------- report

def money(x):
    x = float(x)
    if abs(x - round(x)) < 0.005:
        return "\u20b9" + indian_commas(round(x))
    return "\u20b9" + indian_commas(x, paise=True)


def _num(x):
    x = round(float(x), 2)
    if abs(x - round(x)) < 0.005:
        return str(int(round(x)))
    return "%.2f" % x


def report(result, orders, source=""):
    r = result
    lines = []
    if source:
        lines.append("Copying: %s" % source)
    lines.append("Budget %s, cash buffer %s%% = %s, investing %s, cap %s%% = %s per stock"
                 % (money(r["budget"]), _num(r["cash_buffer_pct"]), money(r["cash_buffer"]),
                    money(r["investable"]), _num(r["max_position_pct"]), money(r["cap"])))
    lines.append("")
    lines.append("%-11s %-24s %8s %14s %12s %8s  %s" % (
        "ticker", "name", "weight", "rupees", "price", "shares", "note"))
    for p in r["positions"]:
        row = "%-11s %-24s %7.2f%% %14s %12s %8s" % (
            p["ticker"], (p["name"] or "")[:24], p["weight"], money(p["inr"]),
            money(p["price"]), p["shares"])
        if p["capped"]:
            if r.get("allocation_cap", r["cap"]) < r["cap"]:
                row += "  capped at %s maximum order" % money(r["allocation_cap"])
            else:
                row += "  capped at %s%%" % _num(r["max_position_pct"])
        lines.append(row)
    lines.append("%-11s %-24s %8s %14s" % ("", "invested", "", money(r["invested"])))
    lines.append("%-11s %-24s %8s %14s" % ("", "cash buffer", "", money(r["cash_buffer"])))
    lines.append("%-11s %-24s %8s %14s" % ("", "left idle", "", money(r["idle"])))
    if r["idle"] >= 1:
        lines.append("")
        why = "whole shares do not divide the budget evenly"
        if r["positions"] and all(p.get("capped") for p in r["positions"]):
            why = "every stock is at its cap; position and order limits leave this cash unallocated"
        lines.append("Left idle %s: %s." % (money(r["idle"]), why))
    for d in r["dropped"]:
        lines.append("Dropped %s: %s" % (d["ticker"], d["reason"]))
    lines.append("")
    lines.append("Proposed orders (whole shares only, CNC delivery; nothing has been placed):")
    for o in orders:
        lines.append("  %s %s %s shares on %s, %s, %s, %s" % (
            o["side"], o["symbol"], o["qty"], o["exchange"], o["product"],
            o["type"], o["time_in_force"]))
    lines.append("")
    lines.append("Next: trader-risk checks every order, then trader-broker asks you "
                 "yes or no for each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Size positions to your budget in whole "
                                             "shares (trader-budget).")
    ap.add_argument("--targets", default="trader/targets.json",
                    help="target weights (default trader/targets.json)")
    ap.add_argument("--weights", help="inline weights instead of a file: "
                                      "RELIANCE=30.67,TCS=23.85")
    ap.add_argument("--config", default="trader/config.json", help="rules")
    ap.add_argument("--budget", type=float, help="override the budget in the config")
    ap.add_argument("--top", type=int, help="keep only the N biggest weights")
    ap.add_argument("--prices", help="prices JSON (whole shares need a price per stock)")
    ap.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                    help="write the proposed orders (default trader/orders.json)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the table")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
        source = ""
        if a.weights:
            rows = parse_weights(weights_from_arg(a.weights))
        else:
            data = read_json(a.targets, "targets file (run trader-copycat, or pass --weights)")
            rows = parse_weights(data)
            if isinstance(data, dict):
                source = data.get("source", "")
        prices = load_prices(a.prices)
        if not prices and os.path.exists("trader/prices.json") and not a.prices:
            prices = load_prices("trader/prices.json")
        result = size(rows, cfg, a.budget, prices, a.top)
        orders = orders_from(result, source)
        if a.write:
            write_orders(a.write, orders, result, cfg, source)
    except SizeError as e:
        print("size.py: %s" % e, file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({"result": result, "orders": orders}, indent=2))
    else:
        print(report(result, orders, source))
        if a.write:
            print("Wrote %d proposed orders to %s" % (len(orders), a.write))
    return 0


if __name__ == "__main__":
    sys.exit(main())
