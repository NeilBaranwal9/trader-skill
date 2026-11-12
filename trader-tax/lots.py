#!/usr/bin/env python3
"""Cost-basis tax lots for trader-tax. Standard library only, no network.

Not tax advice: it does arithmetic on the lots you give it, under the
rules of the Indian Income Tax Act this pack encodes for listed equity
(FY 2026-27 rates). A chartered accountant decides what applies to you.

    python3 lots.py report                          # unrealized gain/loss per stock and lot
    python3 lots.py report --lots                   # every lot, intraday / short / long term
    python3 lots.py sell TCS 10 --price 4100        # what selling 10 TCS realizes (FIFO)
    python3 lots.py sell TCS 10 --price 4100 --record    # it filled: update lots + realized log
    python3 lots.py harvest --min-loss 1000         # tax-loss harvesting candidates
    python3 lots.py harvest --min-loss 1000 --write # write them to trader/orders.json
    python3 lots.py fy                               # realized this fiscal year + tax estimate

Lots live in trader/portfolio.json:

    {"cash": 50000.0, "positions": [{"ticker": "TCS", "shares": 27, "lots": [
        {"id": "TCS-1", "date": "2025-06-10", "shares": 20, "cost": 70000.0}]}]}

"cost" is the lot's total cost basis in rupees. A lot without an "id" gets
TICKER-N by its place in the list.

The rules it applies (listed equity, delivery trades, arithmetic only):
  fifo           sell orders match the oldest buy lots first, strictly:
                 the Income Tax Department mandates FIFO matching per
                 demat account for equity. There is no lot selection.
  holding period  intraday: bought and sold the same day = speculative
                 business income, taxed at slab rates (not estimated here).
                 short term: held 12 months or less = STCG, taxed at 20%
                 under Section 111A.
                 long term: held more than 12 months = LTCG, taxed at
                 12.5% under Section 112A on the net LTCG above the
                 Rs 1,25,000 a year exemption.
  wash sales     India has no 30-day wash-sale rule. Harvested losses can
                 be booked and the stock bought back the next trading day,
                 so `harvest` checks nothing but the numbers.
  friction       a harvest only makes sense if the tax it saves beats the
                 round trip, so `harvest` deducts estimated STT (0.1% on
                 delivery, buy and sell), exchange transaction charges
                 (0.00297% a side), stamp duty (0.015% on the buy) and
                 GST (18% on brokerage plus exchange fees), and proposes
                 only what still nets a saving.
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

EPS = 1e-9
STCG_RATE = 0.20
LTCG_RATE = 0.125
LTCG_EXEMPTION = 125000.0
STT_RATE = 0.001
EXCHANGE_TXN_RATE = 0.0000297
STAMP_DUTY_RATE = 0.00015
GST_RATE = 0.18
TAX_SECTIONS = {"intraday": "speculative business income (slab rates)",
                "short": "Section 111A at 20%",
                "long": "Section 112A at 12.5% over the Rs 1,25,000 exemption"}


class TaxError(Exception):
    pass


def _number(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise TaxError("%s must be a finite number" % name)
    if isinstance(value, bool) or not math.isfinite(number):
        raise TaxError("%s must be a finite number" % name)
    return number


def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise TaxError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise TaxError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    atomic_write_json(path, data)


def day(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except ValueError:
        raise TaxError("not a date (YYYY-MM-DD): %r" % s)


def money(x):
    x = float(x)
    sign = "-" if x < -0.004 else ""
    return "%s\u20b9%s" % (sign, indian_commas(abs(x)))


def fmt_qty(x):
    f = float(x)
    if abs(f - round(f)) < 1e-6:
        return "{:,.0f}".format(round(f))
    return ("%.4f" % f).rstrip("0").rstrip(".")


# ---------------------------------------------------------------- fiscal year

def fy_of(d):
    """The FY a date belongs to: April 1 to March 31. 2026-10-21 -> (2026, 2027)."""
    return (d.year, d.year + 1) if d.month >= 4 else (d.year - 1, d.year)


def fy_bounds(pair):
    return datetime.date(pair[0], 4, 1), datetime.date(pair[1], 3, 31)


def fy_in(pair, d):
    start, end = fy_bounds(pair)
    return start <= d <= end


# ---------------------------------------------------------------- lots

def lots_of(portfolio):
    """{ticker: [lot, ...]} with id, date (date), shares, cost, per_share; oldest first."""
    out = {}
    for p in (portfolio or {}).get("positions", []):
        t = nse_symbol(p.get("ticker") or p.get("symbol") or "")
        if not t:
            continue
        if t in out:
            raise TaxError("duplicate position for %s; keep one position per demat account" % t)
        lots, ids = [], set()
        for i, l in enumerate(p.get("lots", []), 1):
            sh = _number(l.get("shares", 0), "%s lot shares" % t)
            cost = _number(l.get("cost", 0), "%s lot cost" % t)
            if sh < 0 or not sh.is_integer() or cost < 0:
                raise TaxError("%s lots need nonnegative whole shares and nonnegative cost" % t)
            if sh <= EPS:
                continue
            lid = str(l.get("id") or "%s-%d" % (t, i))
            if lid in ids:
                raise TaxError("duplicate lot ID for %s: %s" % (t, lid))
            ids.add(lid)
            lots.append({"id": lid, "date": day(l.get("date")),
                         "shares": sh, "cost": cost, "per_share": cost / sh})
        reported_shares = _number(p.get("shares", sum(l["shares"] for l in lots)), "%s shares" % t)
        if not lots and reported_shares > 0:
            raise TaxError("%s has shares but no lots; add its lots (date, shares, cost) "
                           "to trader/portfolio.json" % t)
        if reported_shares < 0 or abs(reported_shares - sum(l["shares"] for l in lots)) > EPS:
            raise TaxError("%s position shares disagree with its lots" % t)
        # Preserve source order for buys on the same date; IDs are not execution times.
        lots.sort(key=lambda l: l["date"])
        out[t] = lots
    return out


def anniversary(d):
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d.replace(year=d.year + 1, day=28)


def term(acquired, sold):
    """intraday if bought and sold the same day, long if sold MORE than 12
    months after the purchase date, else short. Section 111A / 112A terms."""
    if sold < acquired:
        raise TaxError("sale/report date is before a lot's acquisition date")
    if sold == acquired:
        return "intraday"
    return "long" if sold > anniversary(acquired) else "short"


def term_rate(term_):
    return {"intraday": None, "short": STCG_RATE, "long": LTCG_RATE}.get(term_)


def unrealized(portfolio, prices, today):
    prices = {nse_symbol(t): _number(p, "price for %s" % t) for t, p in prices.items()}
    if any(p <= 0 for p in prices.values()):
        raise TaxError("prices must be positive")
    rows, totals, missing = [], [], []
    for t, lots in sorted(lots_of(portfolio).items()):
        p = prices.get(t)
        if not p:
            missing.append(t)
            continue
        tot = {"ticker": t, "shares": 0.0, "cost": 0.0, "value": 0.0,
               "intraday": 0.0, "short": 0.0, "long": 0.0}
        for l in lots:
            value = l["shares"] * p
            g = value - l["cost"]
            tm = term(l["date"], today)
            rows.append({"ticker": t, "id": l["id"], "date": l["date"].isoformat(),
                         "shares": l["shares"], "cost": round(l["cost"], 2), "price": p,
                         "value": round(value, 2), "gain": round(g, 2), "term": tm,
                         "long_term_on": (anniversary(l["date"]) + datetime.timedelta(days=1)).isoformat()})
            tot["shares"] += l["shares"]
            tot["cost"] += l["cost"]
            tot["value"] += value
            tot[tm] += g
        tot["gain"] = round(tot["value"] - tot["cost"], 2)
        tot["pct"] = round(100.0 * tot["gain"] / tot["cost"], 2) if tot["cost"] else 0.0
        if abs(tot["pct"]) < 0.005:
            tot["pct"] = 0.0
        for k in ("cost", "value", "intraday", "short", "long"):
            tot[k] = round(tot[k], 2)
        totals.append(tot)
    return rows, totals, missing


def pick_lots_fifo(lots, shares):
    """[(lot, shares_taken)] strictly oldest first: FIFO per demat account,
    as the Income Tax Department mandates. There is no lot choice."""
    shares = _number(shares, "shares to sell")
    if shares <= 0 or not shares.is_integer():
        raise TaxError("sell quantity must be a positive whole number of shares")
    lots = sorted(lots, key=lambda l: l["date"])
    held = sum(l["shares"] for l in lots)
    if shares > held + EPS:
        raise TaxError("selling %s shares but only %s are held" % (fmt_qty(shares), fmt_qty(held)))
    out, left = [], shares
    for l in lots:
        if left <= EPS:
            break
        take = min(left, l["shares"])
        out.append((l, take))
        left -= take
    return out


def simulate_sale(lots, shares, price, sold):
    """What a FIFO sale realizes: proceeds, basis, gain, and the split by term."""
    price = _number(price, "sale price")
    if price <= 0:
        raise TaxError("sale price must be positive")
    used, res = [], {"proceeds": 0.0, "basis": 0.0, "intraday": 0.0,
                     "short": 0.0, "long": 0.0}
    for l, take in pick_lots_fifo(lots, shares):
        basis = l["per_share"] * take
        proceeds = price * take
        tm = term(l["date"], sold)
        used.append({"id": l["id"], "acquired": l["date"].isoformat(),
                     "shares": round(take, 6), "basis": round(basis, 2),
                     "proceeds": round(proceeds, 2), "gain": round(proceeds - basis, 2),
                     "term": tm})
        res["proceeds"] += proceeds
        res["basis"] += basis
        res[tm] += proceeds - basis
    res = {k: round(v, 2) for k, v in res.items()}
    res["gain"] = round(res["proceeds"] - res["basis"], 2)
    res["lots"] = used
    return res


# ---------------------------------------------------------------- friction & tax

def round_trip_friction(value_inr, brokerage=0.0):
    """Estimated cost to sell and rebuy: STT 0.1% a side on delivery,
    exchange transaction charges 0.00297% a side, stamp duty 0.015% on the
    buy, GST 18% on brokerage plus exchange fees."""
    value_inr = _number(value_inr, "trade value")
    brokerage = _number(brokerage, "brokerage per side")
    if value_inr < 0 or brokerage < 0:
        raise TaxError("trade value and brokerage must be nonnegative")
    sell_side = value_inr * (STT_RATE + EXCHANGE_TXN_RATE)
    buy_side = value_inr * (STT_RATE + EXCHANGE_TXN_RATE + STAMP_DUTY_RATE)
    gst = GST_RATE * (2 * brokerage + 2 * value_inr * EXCHANGE_TXN_RATE)
    return round(sell_side + buy_side + 2 * brokerage + gst, 2)


def estimate_tax(short, long_):
    """STCG at 20% (Section 111A); LTCG at 12.5% (Section 112A) on the net
    LTCG above the Rs 1,25,000 a year exemption. Arithmetic, not advice."""
    short, long_ = _number(short or 0, "short-term gain"), _number(long_ or 0, "long-term gain")
    # Current-year STCL may offset LTCG; LTCL cannot offset STCG.
    net_long = long_ + min(short, 0.0)
    stcg_tax = round(max(0.0, short) * STCG_RATE, 2)
    ltcg_tax = round(max(0.0, net_long - LTCG_EXEMPTION) * LTCG_RATE, 2)
    return {"short": short, "long": long_, "stcg_tax": stcg_tax, "ltcg_tax": ltcg_tax,
            "total_tax": round(stcg_tax + ltcg_tax, 2),
            "note": "Base tax only; excludes cess, surcharge, other accounts and carried-forward losses."}


# ---------------------------------------------------------------- harvest

def next_trading_day(d):
    """The next day that is not a weekend (exchange holidays are not known
    here; check the calendar)."""
    nd = d + datetime.timedelta(days=1)
    while nd.weekday() >= 5:
        nd += datetime.timedelta(days=1)
    return nd


def _harvest_prefix_sizes(lots, price, today, min_loss, min_pct, realized):
    """Whole-share FIFO candidates at lot, eligibility and tax-rate breakpoints.

    Within a lot, gains and friction are linear in shares. Checking integer
    neighbors of those breakpoints avoids scanning potentially millions of
    shares while allowing a partial lot to stop at the usable tax offset.
    """
    sizes, walked, basis, short, long_, intraday = set(), 0, 0.0, 0.0, 0.0, 0.0
    for lot in lots:
        count = int(lot["shares"])
        if realized is None:
            sizes.add(walked + count)
        else:
            gain = price - lot["per_share"]
            bucket = term(lot["date"], today)
            ds = gain if bucket == "short" else 0.0
            dl = gain if bucket == "long" else 0.0
            current_short = _number(realized.get("short", 0), "recorded short-term gains") + short
            current_long = _number(realized.get("long", 0), "recorded long-term gains") + long_
            total_gain = short + long_ + intraday
            points = {1, count}
            lines = [
                (total_gain + min_loss, gain),
                (total_gain + min_pct * basis / 100, gain + min_pct * lot["per_share"] / 100),
                (current_short, ds),
                (current_long - LTCG_EXEMPTION, dl),
                (current_short + current_long - LTCG_EXEMPTION, ds + dl),
            ]
            for intercept, slope in lines:
                if slope:
                    crossing = -intercept / slope
                    if 0 <= crossing <= count:
                        points.update((math.floor(crossing) - 1, math.floor(crossing),
                                       math.ceil(crossing), math.ceil(crossing) + 1))
            sizes.update(walked + n for n in points if 1 <= n <= count)
        delta = price * count - lot["cost"]
        bucket = term(lot["date"], today)
        if bucket == "short":
            short += delta
        elif bucket == "long":
            long_ += delta
        else:
            intraday += delta
        walked += count
        basis += lot["cost"]
    return sorted(sizes)


def harvest(portfolio, prices, today, min_loss=1000.0, min_pct=0.0, realized=None):
    """Every unrealized loss that FIFO can actually reach: there is no
    wash-sale window in India, so every net-loss FIFO prefix is a candidate.
    A sale always consumes the oldest lots first, so a loss lot sitting
    behind a gain lot can only be sold by realizing the gain in front of it;
    that prefix is only proposed when it still nets a saving after the
    estimated round-trip STT, exchange fees, stamp duty and GST."""
    prices = {nse_symbol(t): _number(p, "price for %s" % t) for t, p in prices.items()}
    if any(p <= 0 for p in prices.values()):
        raise TaxError("prices must be positive")
    min_loss, min_pct = _number(min_loss, "minimum loss"), _number(min_pct, "minimum loss percent")
    if min_loss < 0 or min_pct < 0:
        raise TaxError("harvest thresholds must be nonnegative")
    fy_end = fy_bounds(fy_of(today))[1]
    cands = []
    for t, lots in sorted(lots_of(portfolio).items()):
        p = prices.get(t)
        if not p or not lots:
            continue
        best = None
        for walked in _harvest_prefix_sizes(lots, p, today, min_loss, min_pct, realized):
            sale = simulate_sale(lots, walked, p, today)
            if sale["gain"] >= 0:
                continue
            if realized is not None:
                before = estimate_tax(realized.get("short", 0), realized.get("long", 0))
                after = estimate_tax(realized.get("short", 0) + sale["short"],
                                     realized.get("long", 0) + sale["long"])
                tax_saving = before["total_tax"] - after["total_tax"]
            else:
                # Conditional illustration only: gains in front of a loss also cost tax.
                tax_saving = -(sale["short"] * STCG_RATE + sale["long"] * LTCG_RATE)
            value = sale["proceeds"]
            friction = round_trip_friction(value)
            net = round(tax_saving - friction, 2)
            cost = sum(x["basis"] for x in sale["lots"])
            pct = 100.0 * sale["gain"] / cost if cost else 0.0
            if -sale["gain"] < min_loss or -pct < min_pct:
                continue
            cand = {
                "ticker": t, "price": p, "shares": round(walked, 6),
                "lots": [x["id"] for x in sale["lots"]],
                "all_lots": walked == sum(l["shares"] for l in lots),
                "loss": sale["gain"], "pct": round(pct, 2),
                "short": sale["short"], "long": sale["long"],
                "est_tax_saving": round(tax_saving, 2), "est_friction": friction,
                "est_net_saving": net, "net_positive": net > 0,
                "tax_saving_verified": realized is not None and sale["intraday"] == 0,
                "tax_saving_basis": ("incremental base tax on recorded FY gains" if realized is not None
                                     else "conditional estimate; matching taxable gains not supplied"),
                "rebuy_on_or_after": next_trading_day(today).isoformat(),
                "sell_before": fy_end.isoformat(),
            }
            if best is None or cand["est_net_saving"] > best["est_net_saving"]:
                best = cand
        if best is not None:
            cands.append(best)
    cands.sort(key=lambda c: c["est_net_saving"], reverse=True)
    if realized is not None:
        running_short = _number(realized.get("short", 0), "recorded short-term gains")
        running_long = _number(realized.get("long", 0), "recorded long-term gains")
        for cand in cands:
            before = estimate_tax(running_short, running_long)["total_tax"]
            after = estimate_tax(running_short + cand["short"], running_long + cand["long"])["total_tax"]
            cand["est_tax_saving"] = round(before - after, 2)
            cand["est_net_saving"] = round(cand["est_tax_saving"] - cand["est_friction"], 2)
            cand["net_positive"] = cand["est_net_saving"] > 0
            if cand["net_positive"] and cand["tax_saving_verified"]:
                running_short += cand["short"]
                running_long += cand["long"]
    return cands


def harvest_orders(cands):
    out = []
    for c in cands:
        if not c["net_positive"] or not c.get("tax_saving_verified", False):
            continue
        why = ("tax-loss harvest proposal: sell lots %s for an estimated %s loss "
               "(%s short term, %s long term), saving about %s net after %s of "
               "estimated STT, exchange fees, stamp duty and GST. India has no wash-sale "
               "rule: buy %s back on or after %s. Sell before %s (the financial year "
               "end) for the loss to count this FY. Not tax advice."
               % (", ".join(c["lots"]), money(c["loss"]), money(c["short"]),
                  money(c["long"]), money(c["est_net_saving"]), money(c["est_friction"]),
                  c["ticker"], c["rebuy_on_or_after"], c["sell_before"]))
        out.append({"symbol": c["ticker"], "exchange": "NSE", "side": "sell",
                    "qty": str(int(c["shares"])), "product": "CNC", "type": "market",
                    "time_in_force": "day", "why": why})
    return out


# ---------------------------------------------------------------- record a sale

def record_sale(portfolio, ticker, sale, sold, price, state):
    t = nse_symbol(ticker)
    taken = {u["id"]: u for u in sale["lots"]}
    for p in portfolio.get("positions", []):
        if nse_symbol(p.get("ticker") or p.get("symbol") or "") != t:
            continue
        new = []
        for i, l in enumerate(p.get("lots", []), 1):
            lid = str(l.get("id") or "%s-%d" % (t, i))
            l["id"] = lid
            if lid in taken:
                sh = float(l["shares"])
                take = taken[lid]["shares"]
                l["cost"] = round(float(l["cost"]) * (1 - take / sh), 2) if sh else 0.0
                l["shares"] = round(sh - take, 6)
            if float(l["shares"]) > EPS:
                new.append(l)
        p["lots"] = new
        p["shares"] = round(sum(float(l["shares"]) for l in new), 6)
    portfolio["positions"] = [p for p in portfolio.get("positions", [])
                              if float(p.get("shares", 0)) > EPS]
    portfolio["cash"] = round(float(portfolio.get("cash", 0)) + sale["proceeds"], 2)
    state.setdefault("realized", []).append({
        "date": sold.isoformat(), "symbol": t,
        "shares": round(sum(u["shares"] for u in sale["lots"]), 6),
        "price": price, "proceeds": sale["proceeds"], "basis": sale["basis"],
        "gain": sale["gain"], "intraday": sale["intraday"], "short": sale["short"],
        "long": sale["long"], "lots": sale["lots"]})
    return portfolio, state


def realized_fy(state, fy_pair):
    out = {"intraday": 0.0, "short": 0.0, "long": 0.0, "count": 0}
    for r in (state or {}).get("realized", []):
        if not fy_in(fy_pair, day(r.get("date"))):
            continue
        out["intraday"] += _number(r.get("intraday", 0), "recorded intraday gain")
        out["short"] += _number(r.get("short", 0), "recorded short-term gain")
        out["long"] += _number(r.get("long", 0), "recorded long-term gain")
        out["count"] += 1
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in out.items()}


# ---------------------------------------------------------------- CLI

NOT_ADVICE = ("Not tax advice: arithmetic on your lots under the rules this pack encodes "
              "(FIFO delivery lots, Section 111A at 20% on STCG, Section 112A at 12.5% on "
              "LTCG above the Rs 1,25,000 exemption, speculative income at slab rates). "
              "Check with a chartered accountant before you act.")


def _inputs(a):
    portfolio = read_json(a.portfolio, "portfolio (lots)")
    pdoc = read_json(a.prices, "prices", required=False) or {}
    prices = {nse_symbol(k): _number(v, "price for %s" % k)
              for k, v in (pdoc.get("prices", pdoc) or {}).items()}
    state = read_json(a.state, "tax state", required=False) or {"realized": []}
    today = day(a.today) if a.today else datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date()
    return portfolio, prices, state, today


def cmd_report(a):
    portfolio, prices, state, today = _inputs(a)
    rows, totals, missing = unrealized(portfolio, prices, today)
    if a.json:
        print(json.dumps({"lots": rows, "positions": totals, "missing_prices": missing,
                          "realized_fy": realized_fy(state, fy_of(today))}, indent=2))
        return 0
    print("%-11s %10s %14s %14s %14s %8s" % ("ticker", "shares", "cost", "value",
                                             "gain", "gain %"))
    for t in totals:
        print("%-11s %10s %14s %14s %14s %7.2f%%" % (
            t["ticker"], fmt_qty(t["shares"]), money(t["cost"]), money(t["value"]),
            money(t["gain"]), t["pct"]))
    if a.lots:
        print("")
        print("%-12s %-11s %10s %12s %12s %9s %s" % ("lot", "bought", "shares",
                                                     "cost", "gain", "term", "long term from"))
        for r in rows:
            print("%-12s %-11s %10s %12s %12s %9s %s" % (
                r["id"], r["date"], fmt_qty(r["shares"]), money(r["cost"]),
                money(r["gain"]), r["term"], r["long_term_on"]))
    for t in missing:
        print("No price for %s: add it to trader/prices.json (trader-alerts: "
              "alerts.py quote %s --write)" % (t, t))
    pair = fy_of(today)
    ytd = realized_fy(state, pair)
    print("")
    print("Realized in FY %d-%02d (recorded sales): %s short term, %s long term, "
          "%s intraday (speculative)." % (pair[0], pair[1] % 100, money(ytd["short"]),
                                          money(ytd["long"]), money(ytd["intraday"])))
    print(NOT_ADVICE)
    return 0


def cmd_sell(a):
    portfolio, prices, state, today = _inputs(a)
    t = nse_symbol(a.ticker)
    lots = lots_of(portfolio).get(t)
    if not lots:
        raise TaxError("no lots for %s in %s" % (t, a.portfolio))
    price = a.price if a.price is not None else prices.get(t)
    if price is None:
        raise TaxError("no price for %s: pass --price" % t)
    sale = simulate_sale(lots, float(a.shares), float(price), today)
    ytd = realized_fy(state, fy_of(today))
    before = estimate_tax(ytd["short"], ytd["long"])
    after = estimate_tax(ytd["short"] + sale["short"], ytd["long"] + sale["long"])
    est = {k: round(after[k] - before[k], 2) for k in ("stcg_tax", "ltcg_tax", "total_tax")}
    est["basis"] = "Incremental base tax including recorded FY gains; excludes cess and surcharge."
    if a.json:
        print(json.dumps(dict(sale, tax_estimate=est), indent=2))
    else:
        print("Selling %s %s at %s on %s (FIFO, as the Income Tax Department "
              "mandates for demat equity):" % (fmt_qty(a.shares), t, money(price), today))
        for u in sale["lots"]:
            print("  lot %-10s bought %s  %s shares  basis %s  proceeds %s  %s (%s)"
                  % (u["id"], u["acquired"], fmt_qty(u["shares"]), money(u["basis"]),
                     money(u["proceeds"]), money(u["gain"]), u["term"]))
        print("Total: proceeds %s, basis %s, %s %s (%s short term, %s long term, "
              "%s intraday)." % (money(sale["proceeds"]), money(sale["basis"]),
                                "gain" if sale["gain"] >= 0 else "loss",
                                money(sale["gain"]), money(sale["short"]),
                                money(sale["long"]), money(sale["intraday"])))
        if sale["gain"] > 0:
            print("Estimated tax on this sale at FY 2026-27 rates: about %s (%s STCG, "
                  "%s LTCG)." % (money(est["total_tax"]), money(est["stcg_tax"]),
                                 money(est["ltcg_tax"])))
        print("India has no wash-sale rule: buying %s back tomorrow changes nothing "
              "about this result." % t)
        print(NOT_ADVICE)
    if a.record:
        portfolio, state = record_sale(portfolio, t, sale, today, float(price), state)
        write_json(a.portfolio, portfolio)
        write_json(a.state, state)
        if not a.json:
            print("Recorded: lots updated in %s, sale logged in %s." % (a.portfolio, a.state))
    return 0


VDA_TAX_RATE = 0.30
VDA_CESS_RATE = 0.04
VDA_TDS_RATE = 0.01


def calculate_crypto_vda_tax(trade_results):
    """Section 115BBH: 30% flat tax + 4% health and education cess = 31.2%
    on every positive trade's net gain, with ZERO set-off of losses against
    other trades. Also tracks Section 194S TDS (1% on sell gross value).

    Args:
        trade_results: list of dicts, each with 'pnl' (net INR) and
            'sell_gross' (gross INR sell value).

    Returns dict with tax calculations."""
    total_gross_gains = 0.0
    total_gross_losses = 0.0
    total_sell_gross = 0.0
    per_trade_tax = []

    for t in trade_results:
        pnl = _number(t.get("pnl", 0), "crypto gain")
        sell_gross = _number(t.get("sell_gross", 0), "crypto sale gross")
        if sell_gross < 0:
            raise TaxError("crypto sale gross must be nonnegative")
        total_sell_gross += sell_gross

        if pnl > 0:
            # Section 115BBH: tax on each POSITIVE trade individually, no loss offset
            tax = pnl * VDA_TAX_RATE
            cess = tax * VDA_CESS_RATE
            total_gross_gains += pnl
            per_trade_tax.append({
                "pnl": pnl,
                "tax": round(tax, 2),
                "cess": round(cess, 2),
                "total": round(tax + cess, 2),
            })
        elif pnl < 0:
            total_gross_losses += abs(pnl)

    total_vda_tax = sum(t["tax"] for t in per_trade_tax)
    total_cess = sum(t["cess"] for t in per_trade_tax)
    tds = total_sell_gross * VDA_TDS_RATE

    return {
        "section": "115BBH",
        "rate": "30% flat + 4% cess = 31.2% on positive gains",
        "total_gross_gains": round(total_gross_gains, 2),
        "total_gross_losses": round(total_gross_losses, 2),
        "loss_set_off": "NOT ALLOWED (Section 115BBH)",
        "total_vda_tax": round(total_vda_tax, 2),
        "total_cess": round(total_cess, 2),
        "total_tax_liability": round(total_vda_tax + total_cess, 2),
        "tds_section": "194S",
        "tds_rate": "1% on sell gross",
        "tds_tracked": round(tds, 2),
        "per_trade_tax": per_trade_tax,
    }


def cmd_harvest(a):
    portfolio, prices, state, today = _inputs(a)
    cands = harvest(portfolio, prices, today, a.min_loss, a.min_pct,
                    realized=realized_fy(state, fy_of(today)))
    props = harvest_orders(cands)
    if a.write:
        write_json(a.write, {
            "created_by": "trader-tax", "created_at": datetime.datetime.now()
                              .replace(microsecond=0).isoformat(),
            "status": "proposed",
            "note": ("Tax-loss harvesting proposals, not tax advice. Nothing is placed "
                     "until trader-risk passes each order and you say yes to it in the "
                     "chat."),
            "orders": props})
    if a.json:
        print(json.dumps({"candidates": cands, "orders": props}, indent=2))
        return 0 if cands else 1
    if not cands:
        print("No lot has a loss of at least %s%s." % (money(a.min_loss),
                                                       (" and %s%%" % a.min_pct) if a.min_pct else ""))
        print(NOT_ADVICE)
        return 1
    for c in cands:
        print("%-11s sell %s shares (lots %s) at %s: est. loss %s (%.2f%%), %s short "
              "term, %s long term" % (c["ticker"], fmt_qty(c["shares"]),
                                      ", ".join(c["lots"]), money(c["price"]),
                                      money(c["loss"]), c["pct"], money(c["short"]),
                                      money(c["long"])))
        print("       tax saved about %s, friction about %s, net %s%s"
              % (money(c["est_tax_saving"]), money(c["est_friction"]),
                 money(c["est_net_saving"]), "" if c["net_positive"]
                 else " (NOT proposed: no verified net tax saving)"))
        print("       India has no wash-sale rule: buy it back on or after %s. Sell "
              "before %s (the FY end) for the loss to count this year."
              % (c["rebuy_on_or_after"], c["sell_before"]))
        if c["long"] < 0:
            print("       LTCG losses save at 12.5% only against gains above the "
                  "Rs 1,25,000 exemption; if your net LTCG this FY is under that, "
                  "long-term harvesting saves less.")
    if a.write:
        print("Wrote %d proposed sell order(s) to %s. trader-risk checks them next."
              % (len(props), a.write))
    print(NOT_ADVICE)
    return 0


def cmd_fy(a):
    state = read_json(a.state, "tax state", required=False) or {"realized": []}
    today = day(a.today) if a.today else datetime.datetime.now(
        datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date()
    if a.fy:
        m = a.fy.split("-")
        try:
            pair = (int(m[0]), 2000 + int(m[1]) % 100)
        except (ValueError, IndexError):
            raise TaxError("--fy wants the shape 2026-27")
        if len(m) != 2 or pair[1] != pair[0] + 1 or not 1900 <= pair[0] < 9999:
            raise TaxError("--fy must name consecutive years, for example 2026-27")
    else:
        pair = fy_of(today)
    start, end = fy_bounds(pair)
    tot = realized_fy(state, pair)
    est = estimate_tax(tot["short"], tot["long"])
    if a.json:
        print(json.dumps({"fy": "%d-%02d" % (pair[0], pair[1] % 100),
                          "from": start.isoformat(), "to": end.isoformat(),
                          "realized": tot, "tax_estimate": est}, indent=2))
        return 0
    print("FY %d-%02d (%s to %s), %d recorded sale(s)." % (
        pair[0], pair[1] % 100, start.isoformat(), end.isoformat(), tot["count"]))
    print("  Short-term gains: %s   taxed at 20%% (Section 111A)" % money(tot["short"]))
    print("  Long-term gains:  %s   taxed at 12.5%% (Section 112A) over the %s exemption"
          % (money(tot["long"]), money(LTCG_EXEMPTION)))
    print("  Intraday (speculative): %s   taxed at slab rates, not estimated here"
          % money(tot["intraday"]))
    print("  Estimated tax on the recorded delivery trades: about %s."
          % money(est["total_tax"]))
    print(NOT_ADVICE)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cost-basis lots, FIFO gains, harvesting "
                                             "and the FY summary under Indian rules "
                                             "(trader-tax). Not tax advice.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--portfolio", default="trader/portfolio.json")
        p.add_argument("--prices", default="trader/prices.json")
        p.add_argument("--state", default="trader/state/tax.json")
        p.add_argument("--today", help="YYYY-MM-DD (default: today)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("report", help="unrealized gains and losses")
    common(p)
    p.add_argument("--lots", action="store_true", help="show every lot")
    p = sub.add_parser("sell", help="what a FIFO sale would realize")
    common(p)
    p.add_argument("ticker")
    p.add_argument("shares", type=float)
    p.add_argument("--price", type=float)
    p.add_argument("--record", action="store_true", help="the sale filled: update lots and log it")
    p = sub.add_parser("harvest", help="tax-loss harvesting candidates")
    common(p)
    p.add_argument("--min-loss", type=float, default=1000.0, help="rupees (default 1000)")
    p.add_argument("--min-pct", type=float, default=0.0, help="percent of cost (default 0)")
    p.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                   help="write proposals (default trader/orders.json)")
    p = sub.add_parser("fy", help="realized gains this financial year + tax estimate")
    common(p)
    p.add_argument("--fy", help='the year, e.g. 2026-27 (default: today\'s FY)')
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"report": cmd_report, "sell": cmd_sell, "harvest": cmd_harvest,
                "fy": cmd_fy}[a.cmd](a)
    except TaxError as e:
        print("lots.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
