#!/usr/bin/env python3
"""News monitor for trader-news. Standard library only.

Watches headlines and exchange announcements for the stocks you hold (or
plan to copy) and prints only what is new since the last check, newest
first, with a flag on anything that touches your positions.

    python3 news.py                                   # tickers from trader/portfolio.json or trader/targets.json
    python3 news.py --tickers RELIANCE TCS HDFCBANK
    python3 news.py --tickers INFY --all --hours 72   # everything in the last 3 days, seen or not
    python3 news.py --no-announcements                # headlines only

Sources, one request each per ticker:
  - Google News India, one RSS search per ticker:
    https://news.google.com/rss/search?q=<SYMBOL>+NSE+stock&hl=en-IN&gl=IN&ceid=IN:en
  - NSE corporate announcements (SEBI Regulation 30 of the LODR
    Regulations): results, dividends, buybacks, board changes, credit
    ratings, SAST, legal - the things a listed company must tell the
    exchange the same day:
    https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=<SYMBOL>
  - Two market-wide feeds, once per check, items tagged if they mention
    your tickers or company names: Economic Times Markets
    (https://economictimes.indiatimes.com/markets/rssfeeds/2146842.cms)
    and Moneycontrol (https://www.moneycontrol.com/rss/marketreports.xml).

State: trader/state/news.json remembers what you have seen (30 days), so
an item shows once. Offline: --offline DIR reads google-<SYMBOL>.xml,
announcements-<SYMBOL>.json, et-markets.xml and moneycontrol.xml from DIR.
The tests use it.

Headlines are leads, not facts: open the story before acting, and treat
nothing here as advice.
"""

import argparse
import datetime as _dt
import email.utils
import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import IndiaError, NSEClient, parse_date

GOOGLE_NEWS = ("https://news.google.com/rss/search?q=%s+NSE+stock&hl=en-IN&gl=IN&ceid=IN:en")
ANNOUNCEMENTS = "https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=%s"
ET_MARKETS = "https://economictimes.indiatimes.com/markets/rssfeeds/2146842.cms"
MONEYCONTROL = "https://www.moneycontrol.com/rss/marketreports.xml"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
KEEP_DAYS = 30

IMPORTANT_CATEGORIES = ("financial result", "insider trading / sast", "credit rating",
                        "acquisition", "merger/amalgamation", "delisting", "buy-back",
                        "rights issue", "resignation", "fraud/defaults",
                        "scheme of arrangement", "stock split", "bonus issue",
                        "allotment of securities")
KEYWORDS = [
    ("earnings", r"\bearnings\b|\bresults\b|\bEPS\b|\bquarterly\b|\bQ[1-4]\b|"
                 r"\bboard meeting\b|\bfilings?\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|price target|\boutperform\b|"
                r"\bunderperform\b|\bbrokerage\b"),
    ("legal", r"\blawsuit\b|\bsued\b|\bprobe\b|\binvestigation\b|SEBI order|\bNCLT\b|"
              r"\binsolvency\b|\bcourt\b|\braid\b|\bnotice\b"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|\bmerger\b|\btakeover\b|\bQIP\b|"
             r"\bstake (?:sale|purchase|buy)\b"),
    ("capital", r"\bdividend\b|\bbuyback\b|\bbonus\b|\bstock split\b|"
                r"\brights issue\b|\bIPO\b|\boffer for sale\b"),
    ("people", r"\bCEO\b|\bCFO\b|\bMD\b|\bCMD\b|\bresign|\bsteps down\b|\bappoint"),
    ("risk", r"\bfraud\b|\bdefault\b|\bdelist|\bhack|\bbreach\b|\brecall\b|"
             r"\bfire\b|\bshutdown\b"),
]


class NewsError(Exception):
    pass


# ---------------------------------------------------------------- inputs

def load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def watch_from_files(portfolio="trader/portfolio.json", targets="trader/targets.json"):
    """{ticker: name or None} from your holdings, else from your targets."""
    out = {}
    pf = load_json(portfolio) or {}
    for p in pf.get("positions", []):
        if p.get("ticker"):
            out[str(p["ticker"]).upper()] = p.get("name")
    if not out:
        tg = load_json(targets) or {}
        for w in tg.get("weights", []):
            if w.get("ticker"):
                out[str(w["ticker"]).upper()] = w.get("name")
    return out


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    """Plain RSS fetcher with a pause between calls; offline reads DIR/<name>."""

    def __init__(self, offline=None, pause=0.5):
        self.offline = offline
        self.pause = pause
        self._last = 0.0

    def get(self, url, name):
        if self.offline:
            path = os.path.join(self.offline, name)
            if not os.path.isfile(path):
                raise NewsError("offline: no file %s" % path)
            with open(path, "rb") as fh:
                return fh.read()
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA,
                                                   "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data
        except urllib.error.HTTPError as exc:
            raise NewsError("HTTP %s for %s" % (exc.code, url))
        except urllib.error.URLError as exc:
            raise NewsError("could not reach %s: %s" % (url, exc.reason))


# ---------------------------------------------------------------- parsing

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(el, name):
    for c in el.iter():
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def parse_time(value):
    """RFC 822 (RSS) or ISO 8601 -> aware UTC datetime, or None."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.astimezone(_dt.timezone.utc)


def parse_rss(data, ticker, source):
    """Any RSS feed (Google News India, ET Markets, Moneycontrol) -> items."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise NewsError("RSS for %s is not valid XML: %s" % (ticker, exc))
    out = []
    for it in root.iter("item"):
        title = _text(it, "title")
        link = _text(it, "link")
        guid = _text(it, "guid") or link
        out.append({"id": "rss:" + (guid or title)[:120], "source": source,
                    "kind": "headline", "ticker": str(ticker).upper(),
                    "title": title, "summary": _text(it, "description"),
                    "link": link, "time": parse_time(_text(it, "pubDate"))})
    return out


def announcement_row(d, ticker):
    """One SEBI Regulation 30 announcement from NSE's feed."""
    if not isinstance(d, dict):
        return None
    when = parse_date(d.get("bd") or d.get("dt") or d.get("date"))
    subject = str(d.get("newseSubject") or d.get("subject") or d.get("subCatg")
                  or d.get("category") or "").strip()
    description = str(d.get("attchmntText") or d.get("description") or d.get("text")
                      or "").strip()
    url = str(d.get("attchmntFile") or d.get("url") or d.get("link") or "").strip()
    title = subject or description[:80]
    if not title:
        return None
    return {"id": "ann:%s|%s" % (ticker, (d.get("id") or d.get("seq")
                                          or title + "|" + str(when))),
            "source": "NSE announcements", "kind": "announcement",
            "ticker": str(ticker).upper(), "title": title, "summary": description,
            "link": url, "time": when, "category": subject,
            "important": any(c in subject.lower() for c in IMPORTANT_CATEGORIES)}


def parse_announcements(data, ticker):
    if isinstance(data, dict):
        data = data.get("data") or data.get("announcements") or []
    rows = [r for r in (announcement_row(d, ticker) for d in data or []) if r]
    for r in rows:
        if isinstance(r["time"], _dt.date):
            r["time"] = _dt.datetime(r["time"].year, r["time"].month, r["time"].day, 12,
                                     tzinfo=_dt.timezone(_dt.timedelta(hours=5, minutes=30))) \
                .astimezone(_dt.timezone.utc)
    return rows


def mention_patterns(watch):
    pats = {}
    for t, name in watch.items():
        alts = []
        if len(t) >= 3:
            alts.append(r"\b%s\b" % re.escape(t))
        if name and len(name) >= 4:
            alts.append(r"\b%s\b" % re.escape(name).replace(r"\ ", r"[\s-]"))
        if alts:
            pats[t] = re.compile("|".join(alts), re.I)
    return pats


def tag(items, watch):
    """Which of your tickers each item touches, and why it matters."""
    pats = mention_patterns(watch)
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        touches = {it["ticker"]} if it["ticker"] in watch else set()
        for t, rx in pats.items():
            if rx.search(hay):
                touches.add(t)
        it["touches"] = sorted(touches)
        it["tags"] = [label for label, rx in KEYWORDS if re.search(rx, hay, re.I)]
        if it["kind"] == "announcement" and it.get("important") \
                and "earnings" not in it["tags"] and "results" in it["title"].lower():
            it["tags"].insert(0, "earnings")
    return items


def dedupe(items):
    """One item per story: same id, or same link, or same title the same day."""
    seen, out = {}, []
    for it in items:
        keys = [it["id"], it["link"],
                "%s|%s" % (re.sub(r"\W+", " ", it["title"].lower()).strip(),
                           it["time"].date() if it["time"] else "")]
        hit = next((seen[k] for k in keys if k and k in seen), None)
        if hit is not None:
            for t in it.get("touches", []):
                if t not in hit["touches"]:
                    hit["touches"].append(t)
            hit["touches"].sort()
            continue
        for k in keys:
            if k:
                seen[k] = it
        out.append(it)
    return out


def fingerprint(it):
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- the check

def collect(fetcher, nse, watch, announcements=True, errors=None):
    errors = [] if errors is None else errors
    items = []
    for t in sorted(watch):
        try:
            items += parse_rss(fetcher.get(GOOGLE_NEWS % t, "google-%s.xml" % t), t,
                              "Google News India")
        except NewsError as exc:
            errors.append("headlines for %s: %s" % (t, exc))
    if announcements:
        for t in sorted(watch):
            try:
                data = nse.get_json(ANNOUNCEMENTS % t, name="announcements-%s.json" % t)
                items += parse_announcements(data, t)
            except (NewsError, IndiaError) as exc:
                errors.append("announcements for %s: %s" % (t, exc))
    for url, name, source in ((ET_MARKETS, "et-markets.xml", "Economic Times Markets"),
                              (MONEYCONTROL, "moneycontrol.xml", "Moneycontrol")):
        try:
            items += parse_rss(fetcher.get(url, name), "", source)
        except NewsError as exc:
            errors.append("%s: %s" % (source, exc))
    return items


def select(items, state, now, hours=48, show_all=False):
    """Items within the window; only unseen ones unless show_all."""
    seen = state.setdefault("seen", {})
    cutoff = now - _dt.timedelta(hours=hours)
    out = []
    for it in items:
        if it["time"] is not None and it["time"] < cutoff:
            continue
        fp = fingerprint(it)
        it["new"] = fp not in seen
        if it["new"] or show_all:
            out.append(it)
    out.sort(key=lambda i: (i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = now.isoformat()
    for it in items:
        seen.setdefault(fingerprint(it), stamp)
    cutoff = (now - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


def render(items, errors, now):
    out = []
    if not items:
        out.append("Nothing new.")
    for it in items:
        when = it["time"].strftime("%Y-%m-%d %H:%M UTC") if it["time"] else "time unknown"
        mark = "!" if it.get("important") else " "
        who = ",".join(it["touches"]) or it["ticker"] or "markets"
        out.append("%s %s  %-24s %-18s %s" % (mark, when, who, it["source"], it["title"]))
        extra = []
        if it["tags"]:
            extra.append("tags: " + ", ".join(it["tags"]))
        if it["link"]:
            extra.append(it["link"])
        if extra:
            out.append("      " + "  ".join(extra))
    for e in errors:
        out.append("note: %s" % e)
    out.append("Checked %s. Headlines are leads, not facts; open the story before "
               "acting. Not financial advice." % now.strftime("%Y-%m-%d %H:%M UTC"))
    return "\n".join(out) + "\n"


def _json_ready(items):
    out = []
    for it in items:
        d = dict(it)
        d["time"] = it["time"].isoformat() if it["time"] else None
        out.append(d)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tickers", nargs="*", help="NSE symbols; default: "
                   "trader/portfolio.json, else trader/targets.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--targets", default="trader/targets.json")
    ap.add_argument("--state", default="trader/state/news.json")
    ap.add_argument("--hours", type=float, default=48, help="ignore items older than this")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--no-announcements", action="store_true", help="headlines only")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help="ISO time, for reproducible runs")
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.tickers:
        watch = {t.upper(): None for t in args.tickers}
        known = watch_from_files(args.portfolio, args.targets)
        watch.update({t: known[t] for t in watch if known.get(t)})
    else:
        watch = watch_from_files(args.portfolio, args.targets)
    if not watch:
        print("news: no tickers. Pass --tickers, or create trader/portfolio.json or "
              "trader/targets.json first (/trader-copycat writes targets).",
              file=sys.stderr)
        return 2
    now = parse_time(args.now) if args.now else _dt.datetime.now(_dt.timezone.utc)
    state = load_json(args.state) or {}
    errors = []
    fetcher = Fetcher(offline=args.offline)
    nse = NSEClient(offline=args.offline)
    items = collect(fetcher, nse, watch,
                    announcements=not args.no_announcements, errors=errors)
    items = dedupe(tag(items, watch))
    shown = select(items, state, now, hours=args.hours, show_all=args.all)
    if args.json:
        print(json.dumps({"checked": now.isoformat(), "items": _json_ready(shown),
                          "notes": errors}, indent=2))
    else:
        sys.stdout.write(render(shown, errors, now))
    if not args.dry_run:
        remember(items, state, now)
        folder = os.path.dirname(args.state)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    return 0 if any(i["new"] for i in shown) else 1


if __name__ == "__main__":
    sys.exit(main())
