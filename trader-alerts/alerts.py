#!/usr/bin/env python3
"""Price alerts and the NSE clock for trader-alerts. Standard library only.

    python3 alerts.py clock                            # is the NSE open? next open
    python3 alerts.py quote RELIANCE TCS --write        # quotes -> trader/prices.json
    python3 alerts.py quote --holdings --write          # every ticker in your portfolio and targets
    python3 alerts.py add --symbol RELIANCE --above 2800
    python3 alerts.py add --symbol TCS --stop 3800
    python3 alerts.py add --symbol INFY --pct 3
    python3 alerts.py add --opening-bell
    python3 alerts.py check                            # rings what hit, once; exit 1 if nothing rang
    python3 alerts.py list
    python3 alerts.py reset reliance-above-2800

Rule types:
  above         the price is at or above "price" (a target)
  below / stop  the price is at or below "price" (a stop or a dip to buy)
  pct_move      the price moved "pct" percent or more from the previous close
                (or from "ref" if you give one); "direction": "up" or "down"
  opening_bell  the NSE regular session opened today (rings once per trading day)

An above / below alert rings ONCE and then stays quiet until you reset it,
unless the rule has "rearm": true (it re-arms when the price crosses back).
A pct_move alert rings at most once a day.

Quotes (free, delayed, for alerts only, never for placing orders):
  yahoo  https://query1.finance.yahoo.com/v8/finance/chart/RELIANCE.NS (unofficial
         JSON, one request per ticker; the .NS suffix is added for NSE symbols
         and .BO for BSE, via --exchange; the default)
  nse    https://www.nseindia.com/api/quote-equity?symbol=RELIANCE (the same warm
         session the other skills use; carries the circuit limits, which
         trader-risk reads from trader/prices.json)
  --offline DIR reads <source>-<SYMBOL>.json instead of the network.

The NSE clock: regular session 09:15 to 15:30 IST, pre-open 09:00 to 09:15,
Monday to Friday, closed on the 2026 NSE trading holidays. India has no
daylight saving, so IST is a fixed UTC+5:30. Outside 2026 the clock says
the holiday list is unknown.
"""

import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request
import urllib.parse

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import IndiaError, NSEClient, to_yf_ticker, nse_symbol, clean_number, atomic_write_json, IST

PAUSE = 0.5

NSE_HOLIDAYS = {
    "2026-01-15": "Municipal Corporation Election - Maharashtra",
    "2026-01-26": "Republic Day",
    "2026-03-03": "Holi",
    "2026-03-26": "Ram Navami",
    "2026-03-31": "Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Gandhi Jayanti (Mahatma Gandhi's birthday)",
    "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali Balipratipada",
    "2026-11-24": "Guru Nanak Jayanti",
    "2026-12-25": "Christmas",
}
CALENDAR_YEARS = (2026,)
PRE_OPEN = datetime.time(9, 0)
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)
IST_OFFSET = datetime.timedelta(hours=5, minutes=30)


class AlertError(Exception):
    pass


# ---------------------------------------------------------------- time

def ist_offset(utc):
    """India has no daylight saving: IST is always UTC+5:30."""
    return IST_OFFSET


def to_ist(utc):
    if utc.tzinfo is not None:
        return utc.astimezone(IST).replace(tzinfo=None)
    return utc.replace(tzinfo=None) + ist_offset(utc)


def ist_to_utc(local):
    return local - ist_offset(local)


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as IST."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0,
                                                                    tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise AlertError("--now wants an ISO time like 2026-10-21T09:16 (IST) or ...Z (UTC)")
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def trading_day(d):
    """(is_trading_day, reason). Weekends and the NSE holiday list."""
    if d.weekday() >= 5:
        return False, "weekend"
    if d.year not in CALENDAR_YEARS:
        return False, "holiday calendar unavailable for this year"
    name = NSE_HOLIDAYS.get(d.isoformat())
    if name:
        return False, "NSE holiday: " + name
    return True, ""


def session(d):
    """(open_time, close_time) in IST, or None if closed all day."""
    ok, _ = trading_day(d)
    if not ok:
        return None
    return OPEN, CLOSE


def market_status(now_utc):
    local = to_ist(now_utc)
    d = local.date()
    ok, reason = trading_day(d)
    st = {"now_ist": local.strftime("%Y-%m-%d %H:%M"), "date": d.isoformat(),
          "weekday": local.strftime("%A"), "calendar_known": d.year in CALENDAR_YEARS,
          "open": False, "pre_open": False, "reason": reason}
    s = session(d)
    if s:
        o, c = s
        st["opens"], st["closes"] = o.strftime("%H:%M"), c.strftime("%H:%M")
        st["pre_open_opens"] = PRE_OPEN.strftime("%H:%M")
        if local.time() < PRE_OPEN:
            st["reason"] = "before the pre-open session"
        elif PRE_OPEN <= local.time() < o:
            st["pre_open"] = True
            st["reason"] = "pre-open call auction window (orders collect, no trades yet)"
        elif o <= local.time() < c:
            st["open"] = True
            st["reason"] = "regular session"
        else:
            st["reason"] = "after the close"
    nd = d if (s and local.time() < s[0]) else d + datetime.timedelta(days=1)
    for _ in range(15):
        if session(nd):
            st["next_open"] = "%s %s" % (nd.isoformat(), OPEN.strftime("%H:%M"))
            break
        nd += datetime.timedelta(days=1)
    return st


def is_market_open(market="equity"):
    """True if the market is open. Equity: NSE 09:15-15:30 IST Mon-Fri
    minus NSE holidays. Crypto: always True (24/7)."""
    if market == "crypto":
        return True
    return market_status(parse_now(None))["open"]


CRYPTO_KILLZONES_IST = [
    {"name": "ASIA_KZ", "start": (5, 30), "end": (8, 30)},
    {"name": "LONDON_KZ", "start": (12, 30), "end": (15, 30)},
    {"name": "NY_KZ", "start": (18, 0), "end": (21, 30)},
]


def get_crypto_killzone(now_ist=None):
    """The active crypto killzone in IST, or None.
    ASIA_KZ: 05:30-08:30, LONDON_KZ: 12:30-15:30, NY_KZ: 18:00-21:30.
    Accepts a datetime, a (hour, minute) tuple, or None (uses now)."""
    if now_ist is None:
        now_ist = to_ist(parse_now(None))
    if isinstance(now_ist, (tuple, list)):
        h, m = now_ist[0], now_ist[1]
    else:
        if now_ist.tzinfo is not None:
            now_ist = now_ist.astimezone(IST)
        h, m = now_ist.hour, now_ist.minute
    now_min = h * 60 + m
    for kz in CRYPTO_KILLZONES_IST:
        start = kz["start"][0] * 60 + kz["start"][1]
        end = kz["end"][0] * 60 + kz["end"][1]
        if start <= now_min < end:
            return kz["name"]
    return None


# ---------------------------------------------------------------- quotes

def yahoo_url(sym, exchange="NSE"):
    return "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=1d" \
        % urllib.parse.quote(to_yf_ticker(sym, exchange), safe="")


def nse_url(sym):
    return "https://www.nseindia.com/api/quote-equity?" + urllib.parse.urlencode({"symbol": nse_symbol(sym)})


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise AlertError("%s answered HTTP %d" % (url.split("?")[0], e.code))
    except urllib.error.URLError as e:
        raise AlertError("could not reach %s: %s" % (url.split("/")[2], e.reason))


def parse_yahoo(text, sym):
    try:
        data = json.loads(text)
        res = data["chart"]["result"]
    except (ValueError, KeyError, TypeError):
        raise AlertError("Yahoo returned something unexpected for %s" % sym)
    if not res:
        err = (data.get("chart") or {}).get("error") or {}
        raise AlertError("Yahoo has no data for %s: %s"
                         % (sym, err.get("description", "unknown ticker")))
    m = res[0].get("meta", {})
    price = clean_number(m.get("regularMarketPrice"))
    if price is None or price <= 0:
        raise AlertError("Yahoo has no price for %s" % sym)
    if m.get("currency") not in (None, "INR"):
        raise AlertError("Yahoo returned a non-INR quote for %s" % sym)
    t = m.get("regularMarketTime")
    when = (datetime.datetime.fromtimestamp(t, datetime.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ") if t else "")
    q = (res[0].get("indicators", {}).get("quote") or [{}])[0]
    opens = [x for x in (q.get("open") or []) if x is not None]
    return {"symbol": nse_symbol(sym), "price": price, "open": clean_number(opens[-1]) if opens else None,
            "high": clean_number(m.get("regularMarketDayHigh")), "low": clean_number(m.get("regularMarketDayLow")),
            "prev_close": clean_number(m.get("previousClose") or m.get("chartPreviousClose")),
            "time": when, "currency": m.get("currency"), "source": "yahoo"}


def parse_nse_quote(data, sym):
    price_info = (data or {}).get("priceInfo") or data or {}
    price = clean_number(price_info.get("lastPrice") or (data or {}).get("lastPrice"))
    if price is None or price <= 0:
        raise AlertError("NSE has no price for %s (check the symbol)" % sym)
    meta = (data or {}).get("metadata") or {}
    raw_time = str(meta.get("lastUpdateTime") or "")
    when = raw_time
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%m-%Y %H:%M:%S"):
        try:
            when = datetime.datetime.strptime(raw_time, fmt).replace(tzinfo=IST).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            break
        except ValueError:
            continue
    q = {"symbol": nse_symbol(sym), "price": price,
         "open": clean_number(price_info.get("open")),
         "high": clean_number((price_info.get("intraDayHighLow") or {}).get("max") or price_info.get("dayHigh")),
         "low": clean_number((price_info.get("intraDayHighLow") or {}).get("min") or price_info.get("dayLow")),
         "prev_close": clean_number(price_info.get("previousClose")),
         "time": when,
         "currency": "INR", "source": "nse"}
    for src, dst in (("pricebandupper", "circuit_upper"), ("pricebandlower", "circuit_lower")):
        if price_info.get(src) is not None:
            q[dst] = clean_number(price_info[src])
    return q


def get_quotes(symbols, source="yahoo", offline=None, exchange="NSE", pause=PAUSE):
    """{SYM: quote} and [errors]. One request per ticker, with a pause between."""
    quotes, errors, nse = {}, [], None
    if source == "nse" and exchange != "NSE":
        return {}, ["The NSE quote source does not provide BSE quotes"]
    if source == "nse":
        nse = NSEClient(offline=offline)
    for i, sym in enumerate(symbols):
        sym = nse_symbol(sym)
        try:
            if offline:
                path = os.path.join(offline, "%s-%s.json" % (source, sym))
                if not os.path.exists(path):
                    raise AlertError("no offline quote file %s" % path)
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                if source == "nse":
                    quotes[sym] = parse_nse_quote(json.loads(text), sym)
                else:
                    quotes[sym] = parse_yahoo(text, sym)
            else:
                if i and pause:
                    time.sleep(pause)
                if source == "nse":
                    data = nse.get_json(nse_url(sym))
                    quotes[sym] = parse_nse_quote(data, sym)
                else:
                    quotes[sym] = parse_yahoo(fetch(yahoo_url(sym, exchange)), sym)
        except (AlertError, IndiaError, ValueError, KeyError, TypeError, IndexError, OSError) as e:
            errors.append(str(e))
    return quotes, errors


def write_prices(path, quotes, now_utc, source):
    old = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
        except (ValueError, OSError) as exc:
            raise AlertError("cannot safely merge prices from %s: %s" % (path, exc)) from exc
    if not isinstance(old, dict):
        raise AlertError("prices file must be a JSON object")
    prices = dict(old.get("prices", {}))
    detail = dict(old.get("detail", {}))
    for s, q in quotes.items():
        price = clean_number(q.get("price"))
        if price is None or price <= 0:
            raise AlertError("invalid quote for %s" % s)
        prices[s] = price
        d = {"prev_close": q.get("prev_close"), "time": q.get("time"), "source": q.get("source"),
             "fetched_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "currency": q.get("currency", "INR")}
        for src, dst in (("circuit_upper", "circuit_upper"), ("circuit_lower", "circuit_lower")):
            if q.get(src) is not None:
                d[dst] = q[src]
        detail[s] = d
    doc = {"as_of": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": source,
           "note": "Delayed quotes for alerts and sizing checks. Your broker's price is the one that fills.",
           "prices": prices, "detail": detail}
    _write(path, doc)
    return doc


def _write(path, doc):
    atomic_write_json(path, doc)


def _read(path, default):
    if not path or not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise AlertError("%s is not valid JSON: %s" % (path, e))


# ---------------------------------------------------------------- rules

PRICE_TYPES = {"above", "below", "stop", "target", "pct_move", "opening_bell"}


def validate(rule):
    if not isinstance(rule, dict):
        raise AlertError("each alert rule must be a JSON object")
    t = rule.get("type")
    if t not in PRICE_TYPES:
        raise AlertError("rule %s: unknown type %r" % (rule.get("id"), t))
    if t != "opening_bell" and not rule.get("symbol"):
        raise AlertError("rule %s needs a symbol" % rule.get("id"))
    if t in ("above", "below", "stop", "target") and (clean_number(rule.get("price")) is None or not isinstance(rule.get("price"), (int, float)) or rule["price"] <= 0):
        raise AlertError("rule %s needs a numeric price" % rule.get("id"))
    if t == "pct_move" and (clean_number(rule.get("pct")) is None or not isinstance(rule.get("pct"), (int, float)) or rule["pct"] <= 0):
        raise AlertError("rule %s needs a numeric pct" % rule.get("id"))
    if t == "pct_move" and rule.get("direction") not in (None, "up", "down"):
        raise AlertError("direction must be up or down")
    if rule.get("ref") is not None and (clean_number(rule["ref"]) is None or clean_number(rule["ref"]) <= 0):
        raise AlertError("reference price must be positive and finite")


def _rupees(x):
    return "\u20b9" + ("%.2f" % float(x)).rstrip("0").rstrip(".")


def evaluate(rules, quotes, status, state, now_utc):
    """Pure function. Returns (rings, new_state). Each ring: {id, symbol, message}."""
    state = json.loads(json.dumps(state or {}))
    rung = state.setdefault("rung", {})
    today = status["date"]
    rings = []
    def rang_today(rid):
        value = rung.get(rid)
        if not value:
            return False
        try:
            stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
            return to_ist(stamp).date().isoformat() == today
        except (TypeError, ValueError):
            return False
    for r in rules:
        validate(r)
        rid = r.get("id") or "%s-%s-%s-%s-%s" % (nse_symbol(r.get("symbol", "market")), r["type"],
                r.get("price", r.get("pct", "")), r.get("direction", ""), r.get("ref", ""))
        typ = {"stop": "below", "target": "above"}.get(r["type"], r["type"])
        if typ == "opening_bell":
            if status["open"] and not rang_today(rid):
                rings.append({"id": rid, "symbol": "",
                              "message": "Opening bell: the NSE regular session is "
                                         "open (%s IST)." % status["now_ist"]})
                rung[rid] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            continue
        sym = nse_symbol(r["symbol"])
        q = quotes.get(sym)
        if not q:
            continue
        p = clean_number(q.get("price"))
        if p is None or p <= 0:
            continue
        if typ in ("above", "below"):
            hit = p >= r["price"] if typ == "above" else p <= r["price"]
            if hit and rid not in rung:
                word = "at or above" if typ == "above" else "at or below"
                label = {"stop": "stop", "target": "target"}.get(r["type"], typ)
                rings.append({"id": rid, "symbol": sym,
                              "message": "%s %s %s is %s your %s %s%s." % (
                                  sym, "is" if status["open"] else "last", _rupees(p),
                                  word, label, _rupees(r["price"]),
                                  (" (" + r["note"] + ")") if r.get("note") else "")})
                rung[rid] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            elif not hit and rid in rung and r.get("rearm"):
                del rung[rid]
        elif typ == "pct_move":
            ref = clean_number(r.get("ref") or q.get("prev_close"))
            if ref is None or ref <= 0:
                continue
            move = 100.0 * (p / float(ref) - 1)
            want = r.get("direction")
            hit = abs(move) >= r["pct"] and (not want or (want == "up") == (move > 0))
            if hit and not rang_today(rid):
                rings.append({"id": rid, "symbol": sym,
                              "message": "%s moved %+.2f%% to %s (from %s)."
                                         % (sym, move, _rupees(p), _rupees(ref))})
                rung[rid] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    state["last_check"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    return rings, state


def _n(x):
    if clean_number(x) is None:
        raise AlertError("alert threshold must be finite")
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


# ---------------------------------------------------------------- commands

def holdings(a):
    syms = []
    pf = _read(a.portfolio, {})
    for p in pf.get("positions", []):
        syms.append(str(p.get("ticker") or p.get("symbol") or "").upper())
    tg = _read(a.targets, {})
    for w in tg.get("weights", []) if isinstance(tg, dict) else []:
        syms.append(str(w.get("ticker") or w.get("symbol") or "").upper())
    return [s.replace(".NS", "").replace(".BO", "") for s in syms if s]


def _dedupe(items):
    out = []
    for s in items:
        if s and s not in out:
            out.append(s)
    return out


def cmd_clock(a):
    st = market_status(parse_now(a.now))
    if a.json:
        print(json.dumps(st, indent=2))
    else:
        print("India %s (%s): NSE %s, %s." % (st["now_ist"], st["weekday"],
                                              "OPEN" if st["open"] else "closed",
                                              st["reason"]))
        if st.get("opens"):
            print("Today's session: pre-open %s to %s, regular %s to %s IST."
                  % (st.get("pre_open_opens"), st["opens"], st["opens"], st["closes"]))
        if not st["open"] and st.get("next_open"):
            print("Next open: %s IST." % st["next_open"])
        if not st["calendar_known"]:
            print("Holiday list covers %s only: check nseindia.com for this date."
                  % " and ".join(map(str, CALENDAR_YEARS)))
    return 0 if st["open"] else 1


def _clean_sym(s):
    return nse_symbol(str(s))


def cmd_quote(a):
    syms = _dedupe([_clean_sym(s) for s in a.symbols] + (holdings(a) if a.holdings else []))
    if not syms:
        raise AlertError("which tickers? alerts.py quote RELIANCE TCS, or --holdings")
    now = parse_now(a.now)
    quotes, errors = get_quotes(syms, a.source, a.offline, a.exchange)
    if a.write and quotes:
        write_prices(a.write, quotes, now, a.source)
    if a.json:
        print(json.dumps({"quotes": quotes, "errors": errors}, indent=2))
    else:
        for s in syms:
            q = quotes.get(s)
            if q:
                chg = ""
                if q.get("prev_close"):
                    chg = " (%+.2f%% vs prev close %s)" % (
                        100.0 * (q["price"] / q["prev_close"] - 1), _rupees(q["prev_close"]))
                print("%-10s %s%s  %s  [%s]" % (s, _rupees(q["price"]), chg,
                                                q.get("time", ""), q["source"]))
                if q.get("circuit_upper") or q.get("circuit_lower"):
                    print("           circuit %s to %s" % (
                        _rupees(q.get("circuit_lower", 0)), _rupees(q.get("circuit_upper", 0))))
        for e in errors:
            print("error: " + e)
        if a.write and quotes:
            print("Wrote %d price(s) to %s." % (len(quotes), a.write))
        print("Quotes are delayed and for alerts only. Your broker's price is the one that fills.")
    return 0 if quotes else 1


def cmd_check(a):
    doc = _read(a.rules, None)
    if not doc or not doc.get("rules"):
        raise AlertError("no rules in %s: add one with alerts.py add --symbol RELIANCE "
                         "--above 2800" % a.rules)
    rules = doc["rules"]
    now = parse_now(a.now)
    status = market_status(now)
    syms = _dedupe([_clean_sym(r.get("symbol", "")) for r in rules
                    if r.get("type") != "opening_bell"])
    quotes, errors = (get_quotes(syms, a.source, a.offline, a.exchange) if syms else ({}, []))
    state = _read(a.state, {})
    rings, state = evaluate(rules, quotes, status, state, now)
    if not a.no_write:
        _write(a.state, state)
        if quotes:
            write_prices(a.prices_out, quotes, now, a.source)
    if a.json:
        print(json.dumps({"market": status, "rings": rings, "errors": errors,
                          "quotes": {s: q["price"] for s, q in quotes.items()}}, indent=2))
    else:
        print("NSE %s (%s IST, %s)." % ("OPEN" if status["open"] else "closed",
                                        status["now_ist"], status["reason"]))
        for r in rings:
            print("ALERT " + r["message"])
        if not rings:
            print("Nothing hit. %d rule(s) watched." % len(rules))
        for e in errors:
            print("error: " + e)
        if rings:
            print("An alert is information, not an order. To act on one, size it "
                  "(trader-budget or trader-rebalance), check it (trader-risk) and say "
                  "yes to it (trader-broker).")
    return 0 if rings else 1


def cmd_add(a):
    doc = _read(a.rules, {"rules": []})
    doc.setdefault("rules", [])
    if a.opening_bell:
        rule = {"id": a.id or "opening-bell", "type": "opening_bell"}
    else:
        if not a.symbol:
            raise AlertError("--symbol is required (or --opening-bell)")
        sym = nse_symbol(a.symbol)
        if a.above is not None:
            rule = {"type": "above", "price": a.above}
        elif a.below is not None:
            rule = {"type": "below", "price": a.below}
        elif a.stop is not None:
            rule = {"type": "stop", "price": a.stop}
        elif a.pct is not None:
            rule = {"type": "pct_move", "pct": a.pct}
            if a.direction:
                rule["direction"] = a.direction
        else:
            raise AlertError("give one of --above, --below, --stop or --pct")
        val = rule.get("price", rule.get("pct"))
        rule = dict({"id": a.id or ("%s-%s-%s" % (sym.lower(), rule["type"], _n(val)))},
                    symbol=sym, **rule)
        if a.rearm:
            rule["rearm"] = True
        if a.note:
            rule["note"] = a.note
    validate(rule)
    if any(r.get("id") == rule["id"] for r in doc["rules"]):
        raise AlertError("a rule with id %s already exists" % rule["id"])
    doc["rules"].append(rule)
    _write(a.rules, doc)
    print("Added %s: %s" % (rule["id"], json.dumps(rule)))
    return 0


def cmd_list(a):
    doc = _read(a.rules, {"rules": []})
    state = _read(a.state, {})
    if not doc.get("rules"):
        print("No rules yet.")
        return 1
    for r in doc["rules"]:
        rid = r.get("id")
        rung = state.get("rung", {}).get(rid)
        print("%-26s %s%s" % (rid, json.dumps({k: v for k, v in r.items() if k != "id"}),
                              ("  (rang %s)" % rung) if rung else ""))
    return 0


def cmd_reset(a):
    state = _read(a.state, {})
    if a.id not in state.get("rung", {}):
        print("%s has not rung (nothing to reset)." % a.id)
        return 1
    del state["rung"][a.id]
    _write(a.state, state)
    print("Re-armed %s." % a.id)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Price alerts and the NSE clock (trader-alerts).")
    sub = ap.add_subparsers(dest="cmd")

    def net(p):
        p.add_argument("--source", default="yahoo", choices=["yahoo", "nse"])
        p.add_argument("--exchange", default="NSE", choices=["NSE", "BSE"],
                       help="the exchange whose suffix Yahoo quotes need (default NSE)")
        p.add_argument("--offline", metavar="DIR",
                       help="read <source>-<SYMBOL>.json files, no network")
        p.add_argument("--now", help="pretend it is this time (ISO; no offset = IST)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("clock", help="is the NSE open?")
    p.add_argument("--now")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("quote", help="latest delayed quotes")
    net(p)
    p.add_argument("symbols", nargs="*")
    p.add_argument("--holdings", action="store_true",
                   help="add tickers from your portfolio and targets")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--targets", default="trader/targets.json")
    p.add_argument("--write", nargs="?", const="trader/prices.json", metavar="PATH",
                   help="save to prices.json (default trader/prices.json)")
    p = sub.add_parser("check", help="check every rule, ring what hit")
    net(p)
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--state", default="trader/state/alerts.json")
    p.add_argument("--prices-out", default="trader/prices.json")
    p.add_argument("--no-write", action="store_true")
    p = sub.add_parser("add", help="add a rule")
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--symbol")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--above", type=float)
    g.add_argument("--below", type=float)
    g.add_argument("--stop", type=float)
    g.add_argument("--pct", type=float)
    g.add_argument("--opening-bell", action="store_true")
    p.add_argument("--direction", choices=["up", "down"])
    p.add_argument("--rearm", action="store_true")
    p.add_argument("--note")
    p.add_argument("--id")
    p = sub.add_parser("list", help="list the rules")
    p.add_argument("--rules", default="trader/alerts.json")
    p.add_argument("--state", default="trader/state/alerts.json")
    p = sub.add_parser("reset", help="re-arm a rule that rang")
    p.add_argument("id")
    p.add_argument("--state", default="trader/state/alerts.json")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"clock": cmd_clock, "quote": cmd_quote, "check": cmd_check,
                "add": cmd_add, "list": cmd_list, "reset": cmd_reset}[a.cmd](a)
    except AlertError as e:
        print("alerts.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
