#!/usr/bin/env python3
"""Quarterly results reader for trader-analyst. Standard library only.

Pulls a company's reported Ind-AS numbers, quarter by quarter, and lays out
what changed: revenue, operating profit and OPM %, net profit, EPS, each
against the same quarter a year earlier and the quarter before, with the
trailing twelve months. Numbers are in INR (NSE reports them in rupees
crore; 1 cr = 1e7 INR).

    python3 facts.py RELIANCE
    python3 facts.py RELIANCE TCS INFY --quarters 8
    python3 facts.py RELIANCE ICICIBANK HDFCBANK --metrics trader/metrics.json

Sources (both free, no key; the NSE session warms itself):
  NSE quarterly results   /api/results-comparision?symbol=<SYMBOL>
  Screener.in (fallback)  https://www.screener.in/company/<SYMBOL>/consolidated/

How the quarters are built:
  - NSE's results tape reports each quarter the company filed, audited or
    unaudited; rows the company marked "not applicable" or "not provided"
    become blanks, never zeros.
  - Operating profit is revenue times the reported OPM %. OPM % is the
    number the company reported; when it is missing the operating column
    is blank, not guessed.
  - When NSE has nothing for a symbol (new listings, sometimes mid-caps),
    the tool falls back to Screener.in's consolidated quarters table.

--metrics FILE merges one row per ticker into the JSON the screener reads
(TTM revenue, net income and EPS, latest margins and growth, in INR).
Offline: --offline DIR reads results-<SYMBOL>.json and, for the fallback,
screener-<SYMBOL>.html from DIR. The tests use it.

Numbers only: this tool never says whether a stock is a buy.
"""

import argparse
import datetime as _dt
import html as _html
import json
import math
import os
import re
import sys
import urllib.parse

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import (IndiaError, NSEClient, clean_number, inr_crore,
                                parse_date, atomic_write_json)

NSE_RESULTS = "/api/results-comparision?symbol=%s"
SCREENER_URL = "https://www.screener.in/company/%s/consolidated/"

CRORE = 1e7


# ---------------------------------------------------------------- quarters

MONTH_END = {"01": 31, "02": 28, "03": 31, "04": 30, "05": 31, "06": 30, "07": 31,
             "08": 31, "09": 30, "10": 31, "11": 30, "12": 31}


def quarter_end(period):
    """'Sep 2026', '30-Sep-2026', '2026-09-30' -> the quarter end date."""
    if period is None:
        return None
    s = str(period).strip()
    d = parse_date(s)
    if d is not None:
        return d
    m = re.match(r"^([A-Za-z]{3})[\s/-]*(\d{2,4})$", s)
    if not m:
        return None
    from trader_india_utils import MONTHS
    mon = MONTHS.get(m.group(1)[:3].upper())
    if not mon:
        return None
    year = int(m.group(2))
    if year < 100:
        year += 2000
    day = MONTH_END["%02d" % mon]
    if mon == 2 and year % 4 == 0 and (year % 100 != 0 or year % 400 == 0):
        day = 29
    try:
        return _dt.date(year, mon, day)
    except ValueError:
        return None


def nse_result_row(d):
    """One quarter from NSE's results-comparision tape, in INR (from cr)."""
    if not isinstance(d, dict):
        return None
    end = quarter_end(d.get("bsPeriod") or d.get("period") or d.get("quarter"))
    revenue = clean_number(d.get("revenue"))
    opm = clean_number(d.get("opm"))
    net = clean_number(next((d[k] for k in ("netProfit", "net_profit", "np")
                             if d.get(k) is not None), None))
    eps = clean_number(d.get("eps"))
    if end is None or (revenue is None and net is None):
        return None
    return {"end": end,
            "company": str(d.get("companyName") or d.get("company")
                           or d.get("sm_name") or "").strip(),
            "period": str(d.get("bsPeriod") or end.strftime("%b %Y")),
            "audited": str(d.get("audited") or "").strip(),
            "revenue": None if revenue is None else revenue * CRORE,
            "opm_pct": opm,
            "operating_profit": None if (opm is None or revenue is None)
                                else round(revenue * opm / 100.0 * CRORE, 2),
            "net_income": None if net is None else net * CRORE,
            "eps": eps, "source": "NSE quarterly results"}


def parse_nse_results(data):
    if isinstance(data, dict):
        data = data.get("data") or data.get("results") or []
    rows = [r for r in (nse_result_row(d) for d in data or []) if r]
    by_end = {}
    for r in rows:
        by_end[r["end"]] = r
    return [by_end[e] for e in sorted(by_end, reverse=True)]


SCREENER_ROWS = {"sales": "revenue", "operating profit": "operating_profit",
                 "opm %": "opm_pct", "net profit": "net_income",
                 "eps in rs": "eps", "net profit growth %": "net_growth_pct",
                 "sales growth %": "revenue_growth_pct"}


def _cell_text(cell):
    text = re.sub(r"<[^>]+>", " ", cell)
    return " ".join(_html.unescape(text).split())


def parse_screener(html_text):
    """Screener.in's consolidated quarters table -> the same rows as NSE.
    The table carries id="quarters" itself or sits inside a div that has it."""
    anchor = re.search(r'''<([a-z][a-z0-9]*)\b[^>]*\bid\s*=\s*['"]quarters['"][^>]*>''',
                       html_text, re.I)
    if not anchor:
        raise IndiaError("no quarters section in the Screener.in page")
    # The ID may be on the table itself or on a surrounding section.
    section_start = anchor.start() if anchor.group(1).lower() == "table" else anchor.end()
    m = re.search(r"<table[^>]*>(.*?)</table>", html_text[section_start:], re.S | re.I)
    if not m:
        raise IndiaError("no quarters table in the Screener.in page")
    trs = re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S | re.I)
    grid = [[_cell_text(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S | re.I)]
            for tr in trs]
    if not grid:
        raise IndiaError("Screener.in quarters table is empty")
    labels = [quarter_end(c) for c in grid[0][1:]]
    rows = [{"end": end, "period": end.strftime("%b %Y") if end else "",
             "audited": "", "revenue": None, "opm_pct": None,
             "operating_profit": None, "net_income": None, "eps": None,
             "source": "Screener.in"} for end in labels]
    for cells in grid[1:]:
        if not cells:
            continue
        key = cells[0].strip().lower().rstrip(" +")
        field = SCREENER_ROWS.get(key)
        if field is None:
            continue
        values = [clean_number(c) for c in cells[1:]]
        for i, end in enumerate(labels):
            if end is None or i >= len(values):
                continue
            rows[i][field] = values[i]
    out = []
    for i, r in enumerate(rows):
        if labels[i] is None:
            continue
        if r.get("revenue") not in (None, 0) and r.get("operating_profit") is not None \
                and r.get("opm_pct") is None:
            r["opm_pct"] = round(100.0 * r["operating_profit"] / r["revenue"], 1)
        for key in ("revenue", "operating_profit", "net_income"):
            if r.get(key) is not None:
                r[key] = r[key] * CRORE
        if any(r.get(key) is not None for key in ("revenue", "net_income", "eps")):
            out.append(r)
    if not out:
        raise IndiaError("Screener.in table had no rows this tool reads")
    by_end = {}
    for r in out:
        by_end[r["end"]] = r
    return [by_end[e] for e in sorted(by_end, reverse=True)]


# ---------------------------------------------------------------- fetch

def fetch_quarters(symbol, offline=None, errors=None):
    """NSE first, Screener.in as the fallback. Returns (rows, source)."""
    nse = NSEClient(offline=offline)
    try:
        rows = parse_nse_results(nse.get_json(NSE_RESULTS % urllib.parse.quote(symbol, safe=""),
                                               name="results-%s.json" % symbol))
    except IndiaError as exc:
        if errors is not None:
            errors.append("%s on NSE: %s" % (symbol, exc))
        rows = []
    if rows:
        return rows, "NSE quarterly results"
    try:
        rows = parse_screener(nse.get_text(SCREENER_URL % urllib.parse.quote(symbol, safe=""),
                                            name="screener-%s.html" % symbol))
    except IndiaError as exc:
        if errors is not None:
            errors.append("%s on Screener.in: %s" % (symbol, exc))
        raise IndiaError("no quarterly results for %s from NSE or Screener.in" % symbol)
    return rows, "Screener.in"


# ---------------------------------------------------------------- analysis

def _same_quarter_last_year(rows, end):
    target = end - _dt.timedelta(days=365)
    best = None
    for r in rows:
        gap = abs((r["end"] - target).days)
        if gap <= 10 and (best is None or gap < best[0]):
            best = (gap, r)
    return best[1] if best else None


def pct(a, b):
    if a is None or b in (None, 0):
        return None
    if not math.isfinite(a) or not math.isfinite(b):
        return None
    return round(100.0 * (a - b) / abs(b), 1)


def analyse(rows, quarters=6, name=None, symbol=None):
    """Every number in the report, as a dict. All money in INR."""
    if isinstance(quarters, bool) or not isinstance(quarters, int) or quarters < 1:
        raise IndiaError("quarters must be a positive integer")
    if len({r["end"] for r in rows}) != len(rows):
        raise IndiaError("duplicate period ends: select one consistent results basis first")
    rows = sorted(rows, key=lambda r: r["end"], reverse=True)
    if not rows:
        raise IndiaError("no quarters to analyse for %s" % (symbol or "?"))
    out = []
    for i, r in enumerate(rows[:quarters]):
        prior = _same_quarter_last_year(rows, r["end"])
        prev = rows[i + 1] if i + 1 < len(rows) else None
        if prev and not _adjacent_quarters(r["end"], prev["end"]):
            prev = None
        net_margin = None
        if r.get("net_income") is not None and r.get("revenue"):
            net_margin = round(100.0 * r["net_income"] / r["revenue"], 1)
        out.append({
            "end": r["end"].isoformat(), "period": r["period"],
            "revenue": r.get("revenue"),
            "operating_profit": r.get("operating_profit"),
            "opm_pct": r.get("opm_pct"), "net_income": r.get("net_income"),
            "net_margin": net_margin,
            "eps": r.get("eps"),
            "revenue_yoy": pct(r.get("revenue"), prior.get("revenue") if prior else None),
            "net_income_yoy": pct(r.get("net_income"), prior.get("net_income") if prior else None),
            "eps_yoy": pct(r.get("eps"), prior.get("eps") if prior else None),
            "revenue_qoq": pct(r.get("revenue"), prev.get("revenue") if prev else None),
            "audited": r.get("audited", ""),
        })
    ttm = {}
    if len(rows) >= 4:
        last4 = rows[:4]
        if all(_adjacent_quarters(a["end"], b["end"])
               for a, b in zip(last4, last4[1:])):
            for key in ("revenue", "net_income"):
                if all(r.get(key) is not None for r in last4):
                    ttm[key] = round(sum(r[key] for r in last4), 2)
            if all(r.get("eps") is not None for r in last4):
                ttm["eps"] = round(sum(r["eps"] for r in last4), 2)
    return {"symbol": (symbol or "").upper(), "name": name or (symbol or "").upper(),
            "rows": out, "ttm": ttm, "source": rows[0].get("source", "")}


def _adjacent_quarters(newer, older):
    """Require consecutive calendar quarter ends, not just four nearby rows."""
    return (newer.month in (3, 6, 9, 12) and older.month in (3, 6, 9, 12)
            and (newer.year * 12 + newer.month) - (older.year * 12 + older.month) == 3
            and newer == quarter_end(newer.strftime("%b %Y"))
            and older == quarter_end(older.strftime("%b %Y")))


def changes(result):
    """Plain sentences: what changed in the latest quarter."""
    rows = result["rows"]
    if not rows:
        return []
    cur = rows[0]
    out = []

    def cr(v):
        return "n/a" if v is None else inr_crore(v).replace(" cr", " cr")

    label = "Quarter ending %s (%s)" % (cur["end"], cur["period"])
    line = "%s: revenue %s" % (label, cr(cur["revenue"]))
    if cur["revenue_yoy"] is not None:
        line += " (%+.1f%% vs a year earlier)" % cur["revenue_yoy"]
    line += ", net profit %s" % cr(cur["net_income"])
    if cur["net_income_yoy"] is not None:
        line += " (%+.1f%%)" % cur["net_income_yoy"]
    if cur["eps"] is not None:
        line += ", EPS \u20b9%.2f" % cur["eps"]
        if cur["eps_yoy"] is not None:
            line += " (%+.1f%%)" % cur["eps_yoy"]
    out.append(line + ".")
    if cur["opm_pct"] is not None:
        out.append("Operating margin (OPM) %.1f%%." % cur["opm_pct"])
    if cur["net_margin"] is not None:
        out.append("Net margin %.1f%%." % cur["net_margin"])
    if cur["revenue_qoq"] is not None:
        out.append("Revenue %+.1f%% vs the quarter before (many businesses are "
                   "seasonal: read the year-on-year number first)." % cur["revenue_qoq"])
    if cur["net_income"] is not None and cur["operating_profit"] is not None \
            and cur["net_income"] > cur["operating_profit"]:
        out.append("Net profit is above operating profit: it includes gains outside "
                   "the business (other income, tax items). Read the results "
                   "statement before reading it as growth.")
    return out


# ---------------------------------------------------------------- output

def _cr(v):
    if v is None:
        return "-"
    return "{:,.0f}".format(v / CRORE)


def _p(v):
    return "-" if v is None else "%+.1f%%" % v if v else "0.0%"


def render(result):
    out = ["%s (%s). INR crore except EPS. Source: %s." % (
        result["name"], result["symbol"], result["source"]), ""]
    out.append("%-11s %-9s %10s %8s %6s %10s %7s %8s" % (
        "quarter end", "period", "revenue", "rev yoy", "OPM %", "net pft", "EPS", "EPS yoy"))
    for r in result["rows"]:
        out.append("%-11s %-9s %10s %8s %6s %10s %7s %8s%s" % (
            r["end"], r["period"].strip()[:9], _cr(r["revenue"]), _p(r["revenue_yoy"]),
            "-" if r["opm_pct"] is None else "%.1f" % r["opm_pct"], _cr(r["net_income"]),
            "-" if r["eps"] is None else "%.2f" % r["eps"], _p(r["eps_yoy"]),
            "  unaudited" if r.get("audited", "").upper().startswith("U") else ""))
    t = result["ttm"]
    if t:
        out.append("")
        eps_text = "-" if t.get("eps") is None else "\u20b9%.2f" % t["eps"]
        out.append("Last 4 quarters: revenue %s cr, net profit %s cr, EPS %s." % (
            _cr(t.get("revenue")), _cr(t.get("net_income")), eps_text))
    out.append("")
    out.append("What changed:")
    for line in changes(result):
        out.append("  - " + line)
    out.append("")
    out.append("Numbers only: this tool never says whether a stock is a buy.")
    return "\n".join(out) + "\n"


def metrics_row(result):
    rows = result["rows"]
    cur = rows[0] if rows else {}
    t = result["ttm"]
    return {"ticker": result["symbol"], "name": result["name"],
            "period_end": cur.get("end"),
            "revenue_ttm": t.get("revenue"), "net_income_ttm": t.get("net_income"),
            "eps_ttm": t.get("eps"),
            "revenue_growth_yoy": cur.get("revenue_yoy"),
            "eps_growth_yoy": cur.get("eps_yoy"),
            "net_income_growth_yoy": cur.get("net_income_yoy"),
            "operating_margin": cur.get("opm_pct"), "net_margin": cur.get("net_margin"),
            "source": result["source"]}


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tickers", nargs="*", help="NSE symbols, e.g. RELIANCE TCS")
    ap.add_argument("--quarters", type=int, default=6)
    ap.add_argument("--metrics", metavar="FILE",
                    help="merge a row per ticker into this JSON for the screener")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.tickers:
        ap.print_help()
        return 2
    results, rows, failed, errors = [], [], 0, []
    for t in args.tickers:
        symbol = t.strip().upper().replace(".NS", "").replace(".BO", "").replace("-EQ", "")
        try:
            quarters, source = fetch_quarters(symbol, offline=args.offline, errors=errors)
            result = analyse(quarters, quarters=args.quarters, symbol=symbol,
                             name=next((q.get("company") for q in quarters
                                        if q.get("company")), None))
            result["source"] = source
        except IndiaError as exc:
            print("facts: %s" % exc, file=sys.stderr)
            failed += 1
            continue
        results.append(result)
        rows.append(metrics_row(result))
        if not args.json:
            sys.stdout.write(render(result))
            sys.stdout.write("\n")
    if args.json:
        print(json.dumps(results, indent=2))
    if args.metrics and rows:
        existing = {}
        if os.path.isfile(args.metrics):
            with open(args.metrics, encoding="utf-8") as fh:
                existing = {r["ticker"]: r for r in json.load(fh).get("companies", [])}
        for r in rows:
            existing[r["ticker"]] = r
        atomic_write_json(args.metrics, {"as_of": _dt.date.today().isoformat(), "unit": "INR",
                          "companies": sorted(existing.values(), key=lambda r: r["ticker"])})
        if not args.json:
            print("wrote %s (%d companies)" % (args.metrics, len(existing)))
    for e in errors:
        print("note: %s" % e, file=sys.stderr)
    return 0 if results and not failed else (1 if results else 2)


if __name__ == "__main__":
    sys.exit(main())
