#!/usr/bin/env python3
"""Rebalancer for trader-rebalance. Standard library only, no network.

Compares what you hold (trader/portfolio.json at trader/prices.json) with
your target weights (trader/targets.json, capped by your rules) and proposes
the trades that bring every stock outside the band back to its target.
All quantities are whole shares: NSE and BSE do not sell fractional equity
shares.

    python3 rebalance.py                      # report only
    python3 rebalance.py --band 5 --write     # write trader/orders.json (proposals)
    python3 rebalance.py --sell-untracked     # also sell holdings that are not in the targets
    python3 rebalance.py --json

The rules:
  value         account = cash + every holding at its price (INR)
  targets       weights renormalised to 100 over the stock sleeve, which is the
                account minus your cash buffer; no stock over max_position_pct
                of the account (the excess is shared out, like trader-budget)
  drift         current % of the account minus target %, in percentage points
  band          only stocks drifting MORE than the band trade (default 5
                points, or "rebalance_band_pct" in the config); a trade takes
                the stock all the way back to its target
  sells first   sells are listed before buys, so the cash is there
  whole shares  every trade is floored to a whole number of shares
  cash buffer   buys only spend cash above the buffer; if there is not
                enough, every buy is scaled down by the same share
  min / max     trades under min_order_inr are skipped; a trade over
                max_order_inr is cut to the max (run it again after it fills)
  untracked     holdings not in the targets are left alone and listed, unless
                --sell-untracked

Exit code 0 when there are trades to propose, 1 when nothing is outside the band.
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

DEFAULTS = {"currency": "INR", "exchange": "NSE", "cash_buffer_pct": 10,
            "max_position_pct": 25, "max_order_inr": 200000, "min_order_inr": 500,
            "blocked": [], "rebalance_band_pct": 5, "paper": True}
EPS = 1e-9


class RebalanceError(Exception):
    pass


def _number(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise RebalanceError("%s must be a finite number" % name)
    if isinstance(value, bool) or not math.isfinite(number):
        raise RebalanceError("%s must be a finite number" % name)
    return number


def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise RebalanceError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise RebalanceError("%s is not valid JSON: %s" % (path, e))


def money(x):
    x = float(x)
    sign = "-" if x < -0.004 else ""
    return "%s\u20b9%s" % (sign, indian_commas(abs(x), paise=abs(x - round(x)) >= 0.005))


def fmt_qty(x):
    f = float(x)
    if abs(f - round(f)) < 1e-6:
        return "{:,.0f}".format(round(f))
    return ("%.4f" % f).rstrip("0").rstrip(".")


def parse_targets(doc, blocked=()):
    rows = doc.get("weights", doc) if isinstance(doc, dict) else doc
    out = {}
    if isinstance(rows, dict):
        rows = [{"ticker": k, "weight": v} for k, v in rows.items()]
    blocked = {nse_symbol(b) for b in blocked or []}
    for r in rows or []:
        t = nse_symbol(r.get("ticker") or r.get("symbol") or "")
        w = _number(r.get("weight", 0), "weight for %s" % t)
        if t and w > 0 and t not in blocked:
            out[t] = out.get(t, 0.0) + w
    tot = sum(out.values())
    if not tot:
        raise RebalanceError("no target weights (run trader-copycat, or write "
                             "trader/targets.json)")
    return {t: 100.0 * w / tot for t, w in out.items()}


def capped_targets(weights, sleeve, cap):
    """Rupee target per ticker, proportional to weight, none above the cap."""
    alloc, active, money_left = {}, dict(weights), sleeve
    while active:
        wsum = sum(active.values())
        trial = {t: money_left * w / wsum for t, w in active.items()}
        over = [t for t, v in trial.items() if v > cap + EPS]
        if not over:
            alloc.update(trial)
            break
        for t in over:
            alloc[t] = cap
            money_left -= cap
            del active[t]
        if money_left <= EPS:
            for t in active:
                alloc[t] = 0.0
            break
    return alloc


def holdings_of(portfolio):
    out = {}
    for p in (portfolio or {}).get("positions", []):
        t = nse_symbol(p.get("ticker") or p.get("symbol") or "")
        if not t:
            continue
        n = p.get("shares", p.get("qty"))
        if n is None:
            n = sum(_number(l.get("shares", 0), "lot shares for %s" % t)
                    for l in p.get("lots", []))
        n = _number(n, "shares for %s" % t)
        if n < 0 or not n.is_integer():
            raise RebalanceError("%s shares must be nonnegative whole shares" % t)
        out[t] = out.get(t, 0.0) + n
    return out


def plan(portfolio, prices, weights, cfg, band=None, sell_untracked=False):
    """Pure function: the drift table and the proposed trades."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    band = _number(c["rebalance_band_pct"] if band is None else band, "band")
    cash = _number((portfolio or {}).get("cash", 0), "cash")
    buf_pct = _number(c["cash_buffer_pct"], "cash_buffer_pct")
    cap_pct = _number(c["max_position_pct"], "max_position_pct")
    min_o = _number(c.get("min_order_inr", 0), "min_order_inr")
    max_o = _number(c.get("max_order_inr", 0), "max_order_inr")
    if not 0 <= band <= 100 or cash < 0 or not 0 <= buf_pct < 100 or not 0 < cap_pct <= 100:
        raise RebalanceError("invalid band, cash, buffer or position cap")
    if min_o < 0 or max_o < 0 or (max_o and min_o > max_o):
        raise RebalanceError("invalid minimum/maximum order limits")
    weights = parse_targets(weights, c.get("blocked"))
    prices = {nse_symbol(t): _number(p, "price for %s" % t) for t, p in prices.items()}
    if any(p <= 0 for p in prices.values()):
        raise RebalanceError("prices must be positive")
    held = holdings_of(portfolio)
    need = sorted(set(held) | set(weights), key=lambda t: (-weights.get(t, 0.0), t))
    missing = [t for t in need if not prices.get(t)]
    if missing:
        raise RebalanceError("no price for %s: refresh trader/prices.json "
                             "(trader-alerts: alerts.py quote %s --write)"
                             % (", ".join(missing), " ".join(missing)))
    value = {t: held.get(t, 0.0) * prices[t] for t in need}
    total = cash + sum(value.values())
    if total <= 0:
        raise RebalanceError("the account is empty: nothing to rebalance "
                            "(trader-budget sizes a first buy)")
    buf = total * buf_pct / 100.0
    cap = total * cap_pct / 100.0
    target = capped_targets(weights, total - buf, cap)

    rows, sells, buys, notes = [], [], [], []
    for t in need:
        tracked = t in weights
        tgt = target.get(t, 0.0)
        cur_pct = 100.0 * value[t] / total
        tgt_pct = 100.0 * tgt / total
        drift = cur_pct - tgt_pct
        row = {"ticker": t, "shares": round(held.get(t, 0.0), 6), "price": prices[t],
               "value": round(value[t], 2), "current_pct": round(cur_pct, 2),
               "target_pct": round(tgt_pct, 2),
               "drift": round(drift, 2) if abs(drift) >= 0.005 else 0.0,
               "target_inr": round(tgt, 2), "tracked": tracked, "action": "hold"}
        rows.append(row)
        if not tracked:
            if sell_untracked and held.get(t, 0) > EPS:
                sells.append({"ticker": t, "inr": value[t], "qty": held[t], "all": True,
                              "why": "not in your targets; selling the whole position "
                                     "(--sell-untracked)"})
                row["action"] = "sell all"
            else:
                row["action"] = "untracked, left alone"
            continue
        if abs(drift) <= band + EPS:
            continue
        delta = tgt - value[t]
        why = "drifted %+.1f points from its %.1f%% target (band %s)" % (
            drift, tgt_pct, _n(band))
        if delta < 0:
            sells.append({"ticker": t, "inr": -delta, "qty": None, "all": False, "why": why})
            row["action"] = "sell"
        else:
            buys.append({"ticker": t, "inr": delta, "why": why})
            row["action"] = "buy"

    orders = []
    cash_after = cash
    for s in sells:
        p = prices[s["ticker"]]
        inr = s["inr"]
        if max_o and inr > max_o + EPS:
            notes.append("%s sell cut to your %s max order; run again after it fills"
                         % (s["ticker"], money(max_o)))
            inr = max_o
        qty = min(math.floor(inr / p + EPS), held[s["ticker"]])
        if qty <= EPS or qty * p < min_o - EPS:
            notes.append("%s sell of %s is under your %s minimum order: skipped"
                         % (s["ticker"], money(qty * p), money(min_o)))
            continue
        cash_after += qty * p
        orders.append({"symbol": s["ticker"], "exchange": c.get("exchange", "NSE"),
                       "side": "sell", "qty": str(int(qty)), "product": "CNC",
                       "type": "market", "time_in_force": "day", "why": s["why"],
                       "_inr": round(qty * p, 2)})

    spendable = max(cash_after - buf, 0.0)
    want = sum(b["inr"] for b in buys)
    scale = 1.0
    if want > spendable + EPS:
        scale = spendable / want if want else 0.0
        notes.append("buys scaled to %.0f%%: only %s is free above your %s cash buffer"
                    % (100 * scale, money(spendable), money(buf)))
    for b in buys:
        p = prices[b["ticker"]]
        inr = b["inr"] * scale
        if max_o and inr > max_o + EPS:
            notes.append("%s buy cut to your %s max order; run again after it fills"
                         % (b["ticker"], money(max_o)))
            inr = max_o
        qty = math.floor(inr / p + EPS)
        if qty < 1 or qty * p < min_o - EPS:
            notes.append("%s buy of %s does not reach one whole share or your "
                         "minimum: skipped" % (b["ticker"], money(inr)))
            continue
        orders.append({"symbol": b["ticker"], "exchange": c.get("exchange", "NSE"),
                       "side": "buy", "qty": str(int(qty)), "product": "CNC",
                       "type": "market", "time_in_force": "day", "why": b["why"],
                       "_inr": round(qty * p, 2)})

    spent = sum(o["_inr"] for o in orders if o["side"] == "buy")
    return {"account_value": round(total, 2), "cash": round(cash, 2),
            "cash_buffer": round(buf, 2), "cap": round(cap, 2), "band": band,
            "rows": rows, "orders": orders, "notes": notes,
            "cash_after": round(cash_after - spent, 2)}


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


def clean(orders):
    return [{k: v for k, v in o.items() if not k.startswith("_")} for o in orders]


def report(res):
    lines = ["Account %s (cash %s, buffer %s, cap %s per stock), band %s points"
             % (money(res["account_value"]), money(res["cash"]), money(res["cash_buffer"]),
                money(res["cap"]), _n(res["band"])), ""]
    lines.append("%-11s %10s %10s %14s %9s %9s %8s  %s" % (
        "ticker", "shares", "price", "value", "now %", "target %", "drift", "action"))
    for r in res["rows"]:
        lines.append("%-11s %10s %10s %14s %8.2f%% %8.2f%% %+8.2f  %s"
                     % (r["ticker"], fmt_qty(r["shares"]), money(r["price"]),
                        money(r["value"]), r["current_pct"], r["target_pct"],
                        r["drift"], r["action"]))
    lines.append("")
    if res["orders"]:
        lines.append("Proposed orders, sells first (whole shares, CNC delivery; "
                     "nothing has been placed):")
        for o in res["orders"]:
            lines.append("  %s %s %s shares on %s, %s, %s  (about %s)"
                         % (o["side"], o["symbol"], o["qty"], o["exchange"],
                            o["product"], o["type"], money(o["_inr"])))
        lines.append("Cash after, if all of them fill: about %s." % money(res["cash_after"]))
    else:
        lines.append("Nothing is outside the band. No trades.")
    for n in res["notes"]:
        lines.append("Note: " + n)
    lines.append("")
    lines.append("Selling can realize a taxable gain: check trader-tax (lots.py sell) "
                 "first. Then trader-risk checks every order and trader-broker asks "
                 "you yes or no for each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bring the portfolio back to its target "
                                             "weights in whole shares (trader-rebalance).")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--prices", default="trader/prices.json")
    ap.add_argument("--targets", default="trader/targets.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--band", type=float, help="drift band in percentage points (default 5)")
    ap.add_argument("--sell-untracked", action="store_true",
                    help="sell holdings that are not in the targets")
    ap.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                    help="write the proposals (default trader/orders.json)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = read_json(a.config, "config", required=False) or {}
        portfolio = read_json(a.portfolio, "portfolio (your holdings and cash)")
        pdoc = read_json(a.prices, "prices (trader-alerts: alerts.py quote --holdings --write)")
        prices = {str(k).upper().replace(".NS", ""): float(v)
                  for k, v in (pdoc.get("prices", pdoc) or {}).items()
                  if isinstance(v, (int, float))}
        weights = parse_targets(read_json(a.targets, "targets"), cfg.get("blocked"))
        res = plan(portfolio, prices, weights, cfg, a.band, a.sell_untracked)
        if a.write:
            atomic_write_json(a.write, {"created_by": "trader-rebalance",
                "created_at": datetime.datetime.now().replace(microsecond=0).isoformat(),
                "status": "proposed", "paper": bool(cfg.get("paper", True)),
                "note": ("Proposals only, sells first. Nothing is placed until trader-risk "
                         "passes each order and you say yes to it in the chat."),
                "prices_as_of": pdoc.get("as_of", ""), "orders": clean(res["orders"])})
    except RebalanceError as e:
        print("rebalance.py: %s" % e, file=sys.stderr)
        return 1
    if a.json:
        out = dict(res)
        out["orders"] = clean(res["orders"])
        print(json.dumps(out, indent=2))
    else:
        print(report(res))
        if a.write:
            print("Wrote %d proposed order(s) to %s." % (len(res["orders"]), a.write))
    return 0 if res["orders"] else 1


if __name__ == "__main__":
    sys.exit(main())
