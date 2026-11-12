#!/usr/bin/env python3
"""Bulk and block deal reader for trader-copycat. Standard library only.

India has no 13F: no fund files a full portfolio snapshot anywhere. What is
public, on NSE, is the disclosed trade-level record of qualifying
large deal, plus the quarterly shareholding pattern (Regulation 31 of the
SEBI LODR Regulations) that shows who owns what in aggregate. This tool
reads those, aggregates an investor's net accumulation by symbol, and
turns it into target weights that /trader-budget can size.

(The file keeps its old name, edgar13f.py, from the US edition; there is no
EDGAR and no 13F in it any more.)

    python3 edgar13f.py find damani                 # bundled superstar investors
    python3 edgar13f.py bulk --days 30              # recent bulk deals, per client
    python3 edgar13f.py bulk --client damani
    python3 edgar13f.py block --days 30            # block deals
    python3 edgar13f.py holdings RELIANCE           # Regulation 31 shareholding pattern
    python3 edgar13f.py copy damani --top 5 --out trader/targets.json

Where the data comes from (NSE, free, no key; the session warms itself):
  today's snapshot  /api/snapshot-capital-market-largedeal
  historical bulk   /api/historical/bulk-deals?from=<DD-MM-YYYY>&to=<DD-MM-YYYY>
  shareholding     /api/corporate-share-holdings-master?index=equities

What a bulk or block deal is, and is not:
  - Bulk disclosures cover aggregate transactions crossing the applicable
    share-capital threshold. Block deals use separate exchange windows and
    minimum values; consult the current NSE/SEBI circular. Both name the
    settlement client, so a superstar appears under the account entity,
    not their own name.
  - A deal is one trade, not a portfolio: it sees nothing held before,
    nothing bought or sold below the threshold, and no reason for the trade.
  - The same day can carry a buy for one client and a sell for another.

Weights: net_buy_value is buys minus sells per symbol inside the window,
renormalised to 100 over the kept symbols, rounded to 2 decimals (the shape
trader-budget needs). Symbols the client was a net seller in are never
copied; they are listed as skipped.

Offline: --offline DIR reads largedeal-snapshot.json,
historical-bulk-deals.json and shareholdings-master.json from DIR instead
of the network. The tests use it.
"""

import argparse
import datetime as _dt
import json
import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import (IndiaError, NSEClient, clean_number, inr_crore,
                                parse_date, to_dmy, atomic_write_json)

FILERS = os.path.join(_HERE, "filers.json")
SYMBOLS = os.path.join(_HERE, "symbols.json")

SNAPSHOT = "/api/snapshot-capital-market-largedeal"
HISTORICAL = "/api/historical/%s-deals?from=%s&to=%s"
SHAREHOLDINGS = "/api/corporate-share-holdings-master?index=equities"

CAVEATS = [
    "India has no 13F: a bulk or block deal is one large trade, not a portfolio. "
    "The investor may have sold or added since, and anything below the reporting "
    "threshold is invisible.",
    "Deals settle in the client entity's name, not the person's. The pattern of "
    "trades is public; the reason for them never is.",
    "Shareholding patterns are quarterly (Regulation 31 of the SEBI LODR) and the "
    "large-deal tape is daily; neither is real time.",
    "Education and tooling, not financial advice. Nothing here places an order.",
]


# ---------------------------------------------------------------- investors

def load_investors(path=FILERS):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["investors"]


def load_symbol_names(path=SYMBOLS):
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return {str(k).upper(): v for k, v in json.load(fh).items()}


def name_for(symbol, names=None):
    names = load_symbol_names() if names is None else names
    return names.get(str(symbol).upper(), "")


def find_bundled(query, investors=None):
    """Bundled investors whose name, person, alias or client name contains
    every word of the query."""
    investors = load_investors() if investors is None else investors
    words = [w for w in str(query or "").lower().split() if w]
    hits = []
    for f in investors:
        hay = " ".join([f.get("name", ""), f.get("person", "")]
                      + f.get("aliases", []) + f.get("clients", [])).lower()
        if all(w in hay for w in words):
            hits.append(f)
    return hits


def client_patterns(client):
    """--client takes a bundled investor name or a raw settlement-client
    substring; either way the result is a list of uppercase substrings."""
    hits = find_bundled(client)
    if len(hits) > 1:
        raise IndiaError("ambiguous investor; choose one of: %s" % ", ".join(h["name"] for h in hits))
    if hits:
        out = []
        for h in hits:
            out.extend(h.get("clients", []))
            if h.get("name"):
                out.append(h["name"])
        return [c.upper() for c in out if c]
    return [str(client).strip().upper()]


def client_matches(name, patterns):
    if not patterns:
        return True
    up = str(name or "").strip().upper()
    return bool(up) and any(str(p).strip().upper() in up for p in patterns if str(p).strip())


# ---------------------------------------------------------------- deal rows

def _side(d):
    """'buy' or 'sell' from the many shapes NSE has used for deal rows."""
    for k in ("isBuyer", "is_buyer"):
        v = d.get(k)
        if isinstance(v, bool):
            if v:
                return "buy"
        elif v is not None and str(v).strip().upper() in ("Y", "YES", "TRUE", "1"):
            return "buy"
    for k in ("isSeller", "is_seller"):
        v = d.get(k)
        if isinstance(v, bool):
            if v:
                return "sell"
        elif v is not None and str(v).strip().upper() in ("Y", "YES", "TRUE", "1"):
            return "sell"
    bs = str(d.get("buySell") or d.get("side") or d.get("transaction_type")
             or d.get("mode") or "").strip().upper()
    if bs.startswith("B") or "PURCHASE" in bs or "ACQ" in bs:
        return "buy"
    if bs.startswith("S") or "SALE" in bs or "SELL" in bs or "DISPOSAL" in bs:
        return "sell"
    return None


def deal_row(d, kind):
    """One normalized deal: symbol, client, side, date, quantity, price, value."""
    if not isinstance(d, dict):
        return None
    symbol = str(d.get("symbol") or d.get("sm") or "").strip().upper()
    side = _side(d)
    if not symbol or not side:
        return None
    quantity = clean_number(d.get("quantity") or d.get("qtyTraded") or d.get("qty"))
    price = clean_number(d.get("wap") or d.get("tradePrice") or d.get("price"))
    value = clean_number(d.get("value") or d.get("netTradeValue"))
    if value is None and price is not None and quantity is not None:
        value = price * quantity
    when = parse_date(d.get("date") or d.get("bd") or d.get("secDate")
                      or d.get("trdDate"))
    if value is None or quantity is None or when is None:
        return None
    if quantity <= 0 or value <= 0 or (price is not None and price <= 0):
        return None
    return {"symbol": symbol, "kind": kind, "client": str(d.get("clientName")
                or d.get("client") or "?").strip().upper(),
            "side": side, "date": when, "quantity": quantity,
            "price": price if price is not None else value / quantity,
            "value": value}


def rows_of(data, kind):
    out = []
    for d in data or []:
        row = deal_row(d, kind)
        if row:
            out.append(row)
    return out


def fetch_snapshot(patterns, kinds=("bulk", "block"), offline=None):
    nse = NSEClient(offline=offline)
    data = nse.get_json(SNAPSHOT, name="largedeal-snapshot.json")
    out = []
    if isinstance(data, dict):
        if "bulk" in kinds:
            out += rows_of(data.get("bulkDealsData"), "bulk")
        if "block" in kinds:
            out += rows_of(data.get("blockDealsData"), "block")
    if patterns:
        out = [r for r in out if client_matches(r["client"], patterns)]
    return out


def fetch_historical(patterns, start, end, kind="bulk", offline=None, errors=None):
    nse = NSEClient(offline=offline)
    name = "historical-%s-deals.json" % kind
    try:
        data = nse.get_json(HISTORICAL % (kind, to_dmy(start), to_dmy(end)), name=name)
    except IndiaError as exc:
        if errors is not None:
            errors.append("%s deals: %s" % (kind, exc))
        return []
    rows = rows_of(data.get("data") if isinstance(data, dict) else data, kind)
    rows = [r for r in rows if start <= r["date"] <= end]
    if patterns:
        rows = [r for r in rows if client_matches(r["client"], patterns)]
    return rows


def collect_deals(patterns, start, end, kinds=("bulk", "block"), offline=None, errors=None):
    """Snapshot deals (today) plus historical bulk deals in the window,
    deduplicated, newest first."""
    try:
        rows = fetch_snapshot(patterns, kinds=kinds, offline=offline)
    except IndiaError as exc:
        rows = []
        if errors is not None:
            errors.append("snapshot: %s" % exc)
    for kind in kinds:
        rows += fetch_historical(patterns, start, end, kind=kind, offline=offline,
                                 errors=errors)
    seen, out = set(), []
    for r in rows:
        if not start <= r["date"] <= end:
            continue
        key = (r["date"], r["symbol"], r["client"], r["side"], r["quantity"], r["value"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    out.sort(key=lambda r: (r["date"], r["symbol"], r["client"]), reverse=True)
    return out


# ---------------------------------------------------------------- aggregation

def aggregate(rows):
    """Net accumulation by symbol and by client, buys minus sells."""
    by_symbol, by_client = {}, {}
    for r in rows:
        s = by_symbol.setdefault(r["symbol"], {"symbol": r["symbol"], "bought": 0.0,
                                               "sold": 0.0, "net": 0.0, "bought_qty": 0.0,
                                               "sold_qty": 0.0, "deals": 0})
        c = by_client.setdefault(r["client"], {"client": r["client"], "bought": 0.0,
                                                "sold": 0.0, "net": 0.0, "deals": 0})
        for bag in (s, c):
            bag["deals"] += 1
            if r["side"] == "buy":
                bag["bought"] += r["value"]
            else:
                bag["sold"] += r["value"]
        if r["side"] == "buy":
            s["bought_qty"] += r["quantity"]
        else:
            s["sold_qty"] += r["quantity"]
        s["net"] = s["bought"] - s["sold"]
        c["net"] = c["bought"] - c["sold"]
    for bag in by_symbol.values():
        bag["net_qty"] = round(bag.pop("bought_qty") - bag.pop("sold_qty"), 0)
        for k in ("bought", "sold", "net"):
            bag[k] = round(bag[k], 2)
    symbols = sorted(by_symbol.values(), key=lambda s: (-s["net"], s["symbol"]))
    clients = sorted(by_client.values(), key=lambda c: (-c["net"], c["client"]))
    return symbols, clients


def copy_weights(symbols, top=None, min_pct=0.0, exclude=()):
    """Positive net-buy symbols renormalised to 100 (2 decimals)."""
    if top is not None and (isinstance(top, bool) or not isinstance(top, int) or top < 1):
        raise IndiaError("top must be a positive integer")
    if isinstance(min_pct, bool) or not math.isfinite(min_pct) or not 0 <= min_pct <= 100:
        raise IndiaError("min-pct must be between 0 and 100")
    symbols = sorted(symbols, key=lambda s: (-s["net"], s["symbol"]))
    exclude = {str(e).upper() for e in exclude}
    total_pos = sum(s["net"] for s in symbols if s["net"] > 0 and s.get("net_qty", 1) > 0)
    if total_pos <= 0:
        raise IndiaError("no net accumulation to copy: every symbol in the window "
                         "was sold or flat")
    kept, skipped = [], []
    for s in symbols:
        pct = 100.0 * s["net"] / total_pos
        if s["net"] <= 0 or s.get("net_qty", 1) <= 0:
            skipped.append({"ticker": s["symbol"], "why": "net seller in the window"})
        elif s["symbol"] in exclude:
            skipped.append({"ticker": s["symbol"], "why": "excluded by you"})
        elif pct < min_pct:
            skipped.append({"ticker": s["symbol"], "why": "below --min-pct %.2f" % min_pct})
        else:
            kept.append((s, pct))
    if top:
        for s, _ in kept[top:]:
            skipped.append({"ticker": s["symbol"], "why": "outside the top %d" % top})
        kept = kept[:top]
    base = sum(pct for _, pct in kept)
    if not kept:
        raise IndiaError("nothing left to copy")
    weights = []
    for s, pct in kept:
        weights.append({"ticker": s["symbol"], "name": name_for(s["symbol"]),
                        "weight": round(100.0 * pct / base, 2),
                        "pct_of_net_buys": round(pct, 2),
                        "value_inr": s["net"], "shares": s["net_qty"]})
    return weights, skipped


# ---------------------------------------------------------------- shareholding

CATEGORY_BUCKETS = {
    "promoters": ("PROMOTER",),
    "fii": ("FII", "FOREIGN PORTFOLIO", "FOREIGN INSTITUTION", "SUB-ACCOUNT", "FPI"),
    "dii": ("DII", "MUTUAL FUND", "INSURANCE", "LIFE INSURANCE", "BANKS AND FINANCIAL",
            "FINANCIAL INSTITUTION", "ETF", "VENTURE CAPITAL", "PROVIDENT FUND"),
    "government": ("GOVERNMENT",),
}


def bucket_for(category):
    up = str(category or "").upper()
    if "NON-PROMOTER" in up or "NON PROMOTER" in up or "NONPROMOTER" in up:
        return "public"
    for key in ("promoters", "fii", "dii", "government"):
        if any(p in up for p in CATEGORY_BUCKETS[key]):
            return key
    return "public"


def fetch_shareholdings(symbol, offline=None):
    nse = NSEClient(offline=offline)
    data = nse.get_json(SHAREHOLDINGS, name="shareholdings-master.json")
    rows = data.get("data") if isinstance(data, dict) else data
    symbol = str(symbol).strip().upper()
    out = []
    for d in rows or []:
        sym = str(d.get("symbol") or d.get("sm") or "").strip().upper()
        if sym != symbol:
            continue
        pct = clean_number(d.get("pcTxh") or d.get("pct") or d.get("percent")
                           or d.get("percentage") or d.get("shValue"))
        if pct is None:
            continue
        out.append({"symbol": sym,
                    "company": str(d.get("shName") or d.get("company")
                                   or d.get("sm_name") or "").strip(),
                    "as_of": str(d.get("shpDate") or d.get("asOf") or d.get("date")
                                 or "").strip(),
                    "category": str(d.get("catName") or d.get("category")
                                    or d.get("cat") or "").strip(),
                    "pct": pct})
    if not out:
        raise IndiaError("no shareholding pattern for %s in NSE's master (checked %d "
                         "rows). Is it listed on NSE?" % (symbol, len(rows or [])))
    # Never add percentages from different quarterly snapshots together.
    dated = [(parse_date(r["as_of"]), r) for r in out]
    latest_date = max((d for d, _ in dated if d is not None), default=None)
    if latest_date is not None:
        out = [r for d, r in dated if d == latest_date]
    unique = {}
    for r in out:
        unique[(r["category"], r["pct"])] = r
    out = list(unique.values())
    company, as_of = out[0]["company"], out[0]["as_of"]
    buckets = {"promoters": 0.0, "fii": 0.0, "dii": 0.0, "government": 0.0, "public": 0.0}
    for r in out:
        buckets[bucket_for(r["category"])] += r["pct"]
    if sum(buckets.values()) > 100.1:
        raise IndiaError("shareholding categories overlap or exceed 100%; read the source filing")
    return {"symbol": symbol, "company": company, "as_of": as_of,
            "buckets": {k: round(v, 2) for k, v in buckets.items()}, "rows": out}


# ---------------------------------------------------------------- output

def _qty(x):
    return "{:,.0f}".format(float(x)) if x is not None else "-"


def render_deals(rows, top=None):
    if not rows:
        return "No deals matched.\n"
    out = ["%-12s %-11s %-5s %-42s %-6s %12s %12s" % (
        "date", "symbol", "side", "client", "kind", "shares", "value")]
    shown = rows[:top] if top else rows
    for r in shown:
        out.append("%-12s %-11s %-5s %-42s %-6s %12s %12s" % (
            r["date"].isoformat(), r["symbol"], r["side"], r["client"][:42], r["kind"],
            _qty(r["quantity"]), inr_crore(r["value"])))
    if top and len(rows) > top:
        out.append("     ... %d more" % (len(rows) - top))
    out.append("Value in rupees crore (1 cr = 1e7 INR). Deals name the settlement "
               "client, not the person behind it.")
    return "\n".join(out) + "\n"


def render_agg(symbols, clients):
    out = []
    if clients:
        out.append("Clients (net):")
        for c in clients:
            out.append("  %-46s bought %12s sold %12s net %12s  (%d deals)" % (
                c["client"][:46], inr_crore(c["bought"]), inr_crore(c["sold"]),
                inr_crore(c["net"]), c["deals"]))
        out.append("")
    out.append("Net by symbol:")
    for s in symbols:
        out.append("  %-11s bought %12s sold %12s net %12s  (%d deals)" % (
            s["symbol"], inr_crore(s["bought"]), inr_crore(s["sold"]),
            inr_crore(s["net"]), s["deals"]))
    return "\n".join(out) + "\n"


def render_holdings(h):
    labels = {"promoters": "Promoters (incl. promoter group)",
              "fii": "Foreign institutional / portfolio investors",
              "dii": "Domestic institutional investors",
              "government": "Government", "public": "Public and others"}
    out = ["%s (%s), shareholding pattern as of %s. Source: NSE (Regulation 31 of "
           "the SEBI LODR Regulations)." % (h["company"] or h["symbol"], h["symbol"],
                                            h["as_of"] or "?"), ""]
    for key in ("promoters", "fii", "dii", "government", "public"):
        out.append("  %-46s %6.2f %%" % (labels[key], h["buckets"][key]))
    out.append("")
    out.append("The pattern is aggregate: it does not name any single investor, and "
               "promoter holdings can be pledged or encumbered. Read the company's "
               "Reg 31 filing for the full breakdown.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- CLI

def _common(ap):
    ap.add_argument("--offline", metavar="DIR", help="read every response from files in DIR")
    ap.add_argument("--json", action="store_true", help="print JSON")


def _window(ap):
    ap.add_argument("--days", type=int, default=90,
                    help="how many days back the window runs (default 90)")
    ap.add_argument("--from", dest="days_from", metavar="YYYY-MM-DD",
                    help="window start instead of --days")
    ap.add_argument("--to", metavar="YYYY-MM-DD", help="window end (default today)")
    ap.add_argument("--client", help="an investor from filers.json or a raw client name")


def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("find", help="find a bundled investor by name, alias or client")
    p.add_argument("query", nargs="*")
    _common(p)

    p = sub.add_parser("bulk", help="recent bulk deals, per settlement client")
    _window(p)
    _common(p)
    p.add_argument("--limit", type=int, default=40)

    p = sub.add_parser("block", help="block deals (today's snapshot and any history)")
    _window(p)
    _common(p)
    p.add_argument("--limit", type=int, default=40)

    p = sub.add_parser("holdings", help="the Regulation 31 shareholding pattern")
    p.add_argument("symbol")
    _common(p)

    p = sub.add_parser("copy", help="write trader/targets.json from net accumulation")
    p.add_argument("investor")
    _window(p)
    _common(p)
    p.add_argument("--top", type=int, help="only the N biggest net buys")
    p.add_argument("--min-pct", type=float, default=0.0,
                   help="skip symbols under this %% of net buys")
    p.add_argument("--exclude", nargs="*", default=[], help="symbols to leave out")
    p.add_argument("--out", default="trader/targets.json")
    p.add_argument("--dry-run", action="store_true", help="print, do not write")
    return ap


def main(argv=None):
    args = _parser().parse_args(argv)
    if not args.cmd:
        _parser().print_help()
        return 2
    try:
        return _run(args)
    except IndiaError as exc:
        print("edgar13f: %s" % exc, file=sys.stderr)
        return 2


def _window_dates(args):
    for field in ("to", "days_from"):
        if getattr(args, field, None) and parse_date(getattr(args, field)) is None:
            raise IndiaError("invalid date for %s" % field)
    if getattr(args, "days", 90) < 0:
        raise IndiaError("days must be nonnegative")
    end = parse_date(getattr(args, "to", None)) or _dt.date.today()
    start = parse_date(getattr(args, "days_from", None))
    if start is None:
        start = end - _dt.timedelta(days=getattr(args, "days", 90))
    if start > end:
        raise IndiaError("window start must not follow its end")
    return start, end


def _run(args):
    if args.cmd == "find":
        query = " ".join(args.query)
        hits = find_bundled(query) if query else load_investors()
        if args.json:
            print(json.dumps(hits, indent=2))
            return 0 if hits else 1
        elif not hits:
            print("No bundled investor matched %r. Use --client with the exact "
                  "settlement client name you saw on a deal." % query)
        for h in hits:
            print("%s  %s" % (h["name"], h.get("person", "")))
            if h.get("clients"):
                print("      deals settle as: %s" % ", ".join(h["clients"]))
            if h.get("note"):
                print("      %s" % h["note"])
        return 0 if hits else 1

    offline = getattr(args, "offline", None)
    start, end = _window_dates(args)
    patterns = client_patterns(args.client) if getattr(args, "client", None) else None

    if args.cmd in ("bulk", "block"):
        kinds = ("bulk",) if args.cmd == "bulk" else ("block",)
        errors = []
        rows = collect_deals(patterns, start, end, kinds=kinds, offline=offline, errors=errors)
        dedup = collect_dedup(rows)
        symbols, clients = aggregate(dedup)
        if args.json:
            print(json.dumps({"window": {"from": start.isoformat(), "to": end.isoformat()},
                              "deals": dedup, "by_symbol": symbols, "by_client": clients,
                              "notes": errors}, indent=2, default=str))
        else:
            print("Window %s to %s." % (start.isoformat(), end.isoformat()))
            for e in errors:
                print("note: %s" % e)
            print(render_agg(symbols, clients))
            print(render_deals(dedup, top=args.limit))
        return 0 if dedup else 1

    if args.cmd == "holdings":
        h = fetch_shareholdings(args.symbol, offline=offline)
        if args.json:
            print(json.dumps(h, indent=2))
        else:
            print(render_holdings(h))
        return 0

    patterns = client_patterns(args.investor)
    errors = []
    rows = collect_deals(patterns, start, end, offline=offline, errors=errors)
    dedup = collect_dedup(rows)
    symbols, _ = aggregate(dedup)
    weights, skipped = copy_weights(symbols, top=args.top, min_pct=args.min_pct,
                                    exclude=args.exclude)
    hits = find_bundled(args.investor)
    who = hits[0]["name"] if hits else args.investor
    targets = {
        "source": "NSE bulk and block deals, net accumulation for %s, %s to %s" % (
            who, start.isoformat(), end.isoformat()),
        "as_of": end.isoformat(),
        "investor": who,
        "method": "%s net buys by value, renormalised to 100" % (
            "top %d" % args.top if args.top else "all"),
        "weights": weights,
        "skipped": skipped,
        "caveats": CAVEATS,
        "notes": errors,
        "complete": not errors,
    }
    if args.json or args.dry_run:
        print(json.dumps(targets, indent=2))
    if not args.dry_run:
        atomic_write_json(args.out, targets)
        if not args.json:
            print("wrote %s" % args.out)
            for w in weights:
                print("  %-11s %-28s %6.2f%%  (%s net buys)" % (
                    w["ticker"], (w["name"] or w["ticker"])[:28], w["weight"],
                    inr_crore(w["value_inr"])))
            print("Deals from %s to %s. Next: trader-budget sizes these to your "
                  "budget." % (start.isoformat(), end.isoformat()))
    return 0


def collect_dedup(rows):
    seen, out = set(), []
    for r in rows:
        key = (r["date"], r["symbol"], r["client"], r["side"], r["quantity"], r["value"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    out.sort(key=lambda r: (r["date"], r["symbol"], r["client"]), reverse=True)
    return out


if __name__ == "__main__":
    sys.exit(main())
