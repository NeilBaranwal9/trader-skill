#!/usr/bin/env python3
"""SEBI insider and promoter tracker for trader-pelosi. Standard library only.

The equivalent public record in India is what SEBI's Prohibition of Insider
Trading Regulations require at Regulation 7(2): every promoter, promoter
group member, designated person, director and KMP of a listed company
discloses through the company/exchange reporting process an acquisition or
disposal of shares (and of derivatives) above the threshold. NSE publishes
those disclosures on its insider-trading feed, and this tool reads them
when the feed makes them available. SAST Regulation 29 acquisition/disposal
disclosures sit alongside and are not restricted to promoters.

    python3 ptr.py index                              # recent PIT disclosures
    python3 ptr.py index --symbol RELIANCE
    python3 ptr.py index --person-category Promoters  # promoters only
    python3 ptr.py index --all-modes                  # include ESOPs, gifts, pledges
    python3 ptr.py new                                # only filings not seen at the last check
    python3 ptr.py parse saved-pit.json               # rows from a saved NSE PIT response
    python3 ptr.py sast                               # SAST Regulation 29 disclosures

(The folder keeps its name, trader-pelosi, from the US edition; it tracks
promoter and insider trades now, not members of Parliament.)

Where the data comes from (NSE, free, no key; the session warms itself):
  PIT   /api/corporates-pit?index=equities&from_date=<DD-MM-YYYY>&to_date=<DD-MM-YYYY>
  SAST  /api/corporate-sast-reg29?index=equities

What a PIT disclosure is, and is not:
  - It is public. Insider-to-company reporting and subsequent company-to-
    exchange reporting have separate deadlines. The feed date is not
    necessarily the transaction date or a measure of reporting latency.
  - It shows one disclosed transaction: qty, value, date and mode. It does
    not show a portfolio, other accounts of the person, or any reason.
  - Off-market transfers, ESOPs, gifts and pledges are disclosed too; this
    tool hides them by default (--all-modes shows them) because they are
    usually not open-market signals.

State: `new` remembers which disclosure ids it has shown in
trader/state/pelosi.json, so each one alerts once. Offline:
--offline DIR reads corporates-pit.json and corporate-sast-reg29.json from
DIR instead of the network. The tests use it.
"""

import argparse
import datetime as _dt
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import (IndiaError, NSEClient, clean_number, inr_crore,
                                parse_date, to_dmy, atomic_write_json)

PIT = "/api/corporates-pit?index=equities&from_date=%s&to_date=%s"
SAST = "/api/corporate-sast-reg29?index=equities"
MARKET_DAYS_LATE = 2


# ---------------------------------------------------------------- rows

def side_of(mode):
    up = str(mode or "").upper()
    if "SALE" in up or "SELL" in up or "DISPOSAL" in up:
        return "sell"
    if ("PURCHASE" in up or "ACQ" in up or "ALLOTMENT" in up or "ESOP" in up
            or "BONUS" in up or "RIGHTS" in up):
        return "buy"
    return None


def is_market_deal(mode):
    return str(mode or "").strip().upper().startswith("MARKET")


def pit_row(d):
    """One normalized SEBI PIT Reg 7(2) disclosure."""
    if not isinstance(d, dict):
        return None
    symbol = str(d.get("symbol") or d.get("sm") or "").strip().upper()
    date = parse_date(d.get("date") or d.get("bd") or d.get("dt") or d.get("symDate"))
    shares = clean_number(d.get("secAcq") or d.get("shares") or d.get("quantity"))
    value = clean_number(d.get("secVal") or d.get("value"))
    mode = str(d.get("exchangeMode") or d.get("mode") or d.get("transactionMode")
               or d.get("type") or "").strip()
    if not symbol or date is None or shares is None or shares <= 0:
        return None
    category = str(d.get("personCategory") or d.get("personcategory") or d.get("category")
                   or "").strip()
    person = str(d.get("personName") or d.get("person") or d.get("acqFrom") or "").strip()
    price = clean_number(d.get("price"))
    if (price is not None and price <= 0) or (value is not None and value < 0):
        return None
    if price is None and value is not None and shares:
        price = value / shares
    if value is None and price is not None:
        value = price * shares
    return {
        "id": "pit|%s|%s|%s|%s|%s|%s|%s" % (symbol, date.isoformat(), category,
                                            person or "-", mode or "-",
                                            shares, value if value is not None else "-"),
        "symbol": symbol,
        "series": str(d.get("series") or d.get("smSeries") or "EQ").strip(),
        "date": date.isoformat(),
        "person_category": category,
        "person": person,
        "mode": mode,
        "side": side_of(d.get("acqMode") or d.get("transactionType") or mode),
        "market_deal": is_market_deal(mode),
        "shares": shares,
        "price": price,
        "value_inr": value,
        "security_type": str(d.get("secType") or d.get("securityType") or d.get("secDesc")
                             or "Equity Shares").strip(),
    }


def parse_pit(data):
    if isinstance(data, dict):
        data = data.get("data") or data.get("corpPITData") or []
    rows = [r for r in (pit_row(d) for d in data or []) if r]
    rows = list({r["id"]: r for r in rows}.values())
    rows.sort(key=lambda r: (r["date"], r["symbol"]), reverse=True)
    return rows


def sast_row(d):
    if not isinstance(d, dict):
        return None
    symbol = str(d.get("symbol") or d.get("sm") or d.get("target") or "").strip().upper()
    date = parse_date(d.get("date") or d.get("bd") or d.get("dt"))
    shares = clean_number(d.get("shares") or d.get("secAcq") or d.get("quantity"))
    value = clean_number(d.get("value") or d.get("secVal"))
    if not symbol or date is None:
        return None
    return {
        "id": "sast|%s|%s|%s|%s|%s" % (symbol, date.isoformat(),
                                        str(d.get("acquirer") or d.get("person") or "-"),
                                        shares if shares is not None else "-",
                                        value if value is not None else "-"),
        "symbol": symbol,
        "date": date.isoformat(),
        "acquirer": str(d.get("acquirer") or d.get("person") or d.get("personName")
                        or "").strip(),
        "shares": shares,
        "value_inr": value,
        "category": str(d.get("personCategory") or d.get("category") or "").strip(),
        "note": str(d.get("note") or d.get("remarks") or "").strip(),
    }


def parse_sast(data):
    if isinstance(data, dict):
        data = data.get("data") or []
    rows = [r for r in (sast_row(d) for d in data or []) if r]
    rows.sort(key=lambda r: (r["date"], r["symbol"]), reverse=True)
    return rows


# ---------------------------------------------------------------- select

def category_matches(category, query):
    """'promoters' matches 'Promoters' and 'Promoter Group'; 'KMP' matches
    'KMP'. The trailing 's' is dropped so plurals fold into the singular."""
    cat = str(category or "").lower()
    q = str(query or "").lower().rstrip("s")
    return bool(q) and q in cat


def select(rows, symbols=(), categories=(), market_only=True, all_modes=False,
           since=None):
    """Filter PIT rows: symbols, person categories, market deals only unless
    --all-modes, and the since date."""
    out = []
    for r in rows:
        if symbols and r["symbol"] not in {s.upper() for s in symbols}:
            continue
        if categories and not any(category_matches(r["person_category"], c)
                                  for c in categories):
            continue
        if market_only and not all_modes and not r["market_deal"]:
            continue
        if since and r["date"] < since.isoformat():
            continue
        out.append(r)
    return out


def load_pit(start, end, offline=None):
    nse = NSEClient(offline=offline)
    rows = parse_pit(nse.get_json(PIT % (to_dmy(start), to_dmy(end)),
                                  name="corporates-pit.json"))
    return [r for r in rows if start.isoformat() <= r["date"] <= end.isoformat()]


def load_sast(offline=None):
    nse = NSEClient(offline=offline)
    return parse_sast(nse.get_json(SAST, name="corporate-sast-reg29.json"))


# ---------------------------------------------------------------- state

def load_state(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return {"seen": [], "last_check": None}


def save_state(path, state):
    atomic_write_json(path, state)


def new_since(rows, state, today, first_days=45):
    """Rows not shown before. On the first run: only the last first_days days,
    so the first check is not a wall of history."""
    seen = set(state.get("seen", []))
    if state.get("last_check") is None:
        cutoff = (today - _dt.timedelta(days=first_days)).isoformat()
        return [r for r in rows if cutoff <= r["date"] <= today.isoformat() and r["id"] not in seen]
    return [r for r in rows if r["id"] not in seen and r["date"] <= today.isoformat()]


# ---------------------------------------------------------------- output

def watchlist(args):
    tickers = {t.upper() for t in (args.tickers or [])}
    path = getattr(args, "portfolio", None)
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            for p in json.load(fh).get("positions", []):
                if p.get("ticker"):
                    tickers.add(str(p["ticker"]).upper())
    return tickers


def describe(row):
    who = row["person_category"] or "insider"
    if row["person"]:
        who = "%s (%s)" % (row["person"], who)
    verb = "bought" if row["side"] == "buy" else ("sold" if row["side"] == "sell"
                                                 else "transferred")
    what = "%s %s shares of %s" % ("{:,}".format(int(round(row["shares"]))) if row["shares"] else "?",
                                  verb, row["symbol"])
    if row["value_inr"] is not None:
        what += " worth %s" % inr_crore(row["value_inr"])
    if row["price"] is not None:
        what += " (about \u20b9%.2f a share)" % row["price"]
    bits = [who, what, row["mode"] or "disclosure", "on %s" % row["date"]]
    return ", ".join(bits)


def render_index(rows, watch=()):
    if not rows:
        return "No matching disclosures.\n"
    out = []
    for r in rows:
        flag = "  <- %s is on your list" % r["symbol"] if r["symbol"] in watch else ""
        out.append("%s  %-11s %-28s %-14s %-22s %12s %12s%s" % (
            r["date"], r["symbol"], (r["person"] or "-")[:28],
            r["person_category"][:14], (r["mode"] or "-")[:22],
            "{:,}".format(int(round(r["shares"]))) if r["shares"] else "-",
            inr_crore(r["value_inr"]) if r["value_inr"] is not None else "-", flag))
    out.append("Public disclosures under SEBI PIT Regulation 7(2). Reporting and "
               "publication can lag transactions; verify dates in the filing.")
    return "\n".join(out) + "\n"


def render_new(rows, watch=()):
    out = []
    for r in rows:
        out.append("NEW %s. %s%s" % (
            r["id"], describe(r), "  <- %s is on your list" % r["symbol"]
            if r["symbol"] in watch else ""))
    if not out:
        out.append("Nothing new since the last check.")
    out.append("Public disclosures under SEBI PIT Regulation 7(2). Reporting and "
               "publication can lag transactions; verify dates in the filing.")
    return "\n".join(out) + "\n"


def render_sast(rows):
    if not rows:
        return "No SAST Regulation 29 disclosures.\n"
    out = []
    for r in rows:
        who = r["acquirer"] or r["category"] or "?"
        out.append("%s  %-11s %-36s %12s %12s  %s" % (
            r["date"], r["symbol"], who[:36],
            "{:,}".format(int(round(r["shares"]))) if r["shares"] else "-",
            inr_crore(r["value_inr"]) if r["value_inr"] is not None else "-",
            r["note"]))
    out.append("SAST Regulation 29: substantial acquisition/disposal disclosures. "
               "Public filings; not restricted to promoters.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- CLI

def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--days", type=int, default=90,
                       help="how many days back to read (default 90)")
        p.add_argument("--from", dest="days_from", metavar="YYYY-MM-DD")
        p.add_argument("--to", metavar="YYYY-MM-DD")
        p.add_argument("--offline", metavar="DIR", help="read corporates-pit.json and "
                       "corporate-sast-reg29.json from DIR")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("index", help="list recent PIT disclosures")
    common(p)
    p.add_argument("--symbol", action="append", help="one symbol; repeat for more")
    p.add_argument("--person-category", action="append",
                   help="Promoters, Promoter Group, Director, KMP, ...; repeatable")
    p.add_argument("--all-modes", action="store_true",
                   help="include off-market, ESOP, gift and pledge disclosures")
    p.add_argument("--since", metavar="YYYY-MM-DD")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--tickers", nargs="*", help="flag disclosures in these symbols")
    p.add_argument("--portfolio", default="trader/portfolio.json")

    p = sub.add_parser("new", help="disclosures not shown at the last check")
    common(p)
    p.add_argument("--symbol", action="append")
    p.add_argument("--person-category", action="append")
    p.add_argument("--all-modes", action="store_true")
    p.add_argument("--since", metavar="YYYY-MM-DD")
    p.add_argument("--state", default="trader/state/pelosi.json")
    p.add_argument("--today", metavar="YYYY-MM-DD", help="for reproducible runs")
    p.add_argument("--dry-run", action="store_true", help="do not update the state file")
    p.add_argument("--tickers", nargs="*")
    p.add_argument("--portfolio", default="trader/portfolio.json")

    p = sub.add_parser("parse", help="rows from a saved NSE PIT JSON response")
    p.add_argument("json_file")
    p.add_argument("--symbol", action="append")
    p.add_argument("--person-category", action="append")
    p.add_argument("--all-modes", action="store_true")
    p.add_argument("--tickers", nargs="*")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("sast", help="SAST Regulation 29 disclosures")
    common(p)
    p.add_argument("--limit", type=int, default=50)
    return ap


def _window(args):
    for field in ("to", "days_from", "since", "today"):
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


def _fetch_and_filter(args, offline):
    start, end = _window(args)
    rows = load_pit(start, end, offline=offline)
    return select(rows, symbols=getattr(args, "symbol", None) or (),
                 categories=getattr(args, "person_category", None) or (),
                 market_only=not getattr(args, "all_modes", False),
                 since=parse_date(getattr(args, "since", None))), start, end


def main(argv=None):
    args = _parser().parse_args(argv)
    if not args.cmd:
        _parser().print_help()
        return 2
    try:
        return _run(args)
    except (IndiaError, OSError, ValueError) as exc:
        print("ptr: %s" % exc, file=sys.stderr)
        return 2


def _run(args):
    if args.cmd == "parse":
        with open(args.json_file, encoding="utf-8") as fh:
            data = json.load(fh)
        rows = select(parse_pit(data), symbols=args.symbol or (),
                      categories=args.person_category or (),
                      market_only=not args.all_modes)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            sys.stdout.write(render_index(rows, watchlist(args)))
        return 0 if rows else 1

    offline = getattr(args, "offline", None)

    if args.cmd == "sast":
        start, end = _window(args)
        rows = [r for r in load_sast(offline=offline)
                if start.isoformat() <= r["date"] <= end.isoformat()][:args.limit]
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            sys.stdout.write(render_sast(rows))
        return 0 if rows else 1

    rows, start, end = _fetch_and_filter(args, offline)

    if args.cmd == "index":
        rows = rows[:args.limit]
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            sys.stdout.write(render_index(rows, watchlist(args)))
        return 0 if rows else 1

    today = parse_date(args.today) or _dt.date.today()
    state = load_state(args.state)
    fresh = new_since(rows, state, today)
    watch = watchlist(args)
    if args.json:
        print(json.dumps({"new": fresh, "state": {"seen": len(state.get("seen", []))}},
                         indent=2))
    else:
        sys.stdout.write(render_new(fresh, watch))
    if not args.dry_run:
        seen = set(state.get("seen", []))
        seen.update(r["id"] for r in rows)
        state["seen"] = sorted(seen)
        state["last_check"] = _dt.datetime.now().replace(microsecond=0).isoformat()
        save_state(args.state, state)
    return 0 if fresh else 1


if __name__ == "__main__":
    sys.exit(main())
