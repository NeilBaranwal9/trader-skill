#!/usr/bin/env python3
"""Shared NSE/BSE session and ticker helpers for the trader-* India skills.

NSE India (https://www.nseindia.com) answers bare urllib requests with 403
Forbidden until the session carries its cookies (nsit, nseappid), so
NSEClient warms the session by loading the home page before any /api/*
call and refreshes the cookies automatically when a call answers 401/403.

    from trader_india_utils import NSEClient, to_yf_ticker

    nse = NSEClient()                      # live
    nse = NSEClient(offline="fixtures/x")  # tests: read <name> files from a folder
    deals = nse.get_json("/api/snapshot-capital-market-largedeal",
                         name="largedeal-snapshot.json")
    html = nse.get_text("https://www.screener.in/company/TCS/consolidated/",
                        name="screener-TCS.html")

    to_yf_ticker("RELIANCE")        -> "RELIANCE.NS"  (Yahoo Finance chart calls)
    to_yf_ticker("TCS.NS", "BSE")  -> "TCS.BO"
    to_yf_ticker("M&M")             -> "M&M.NS"

Yahoo Finance's v8/finance/chart endpoint needs the exchange suffix; the
files in trader/ keep clean NSE symbols (RELIANCE, TCS, HDFCBANK, INFY,
ICICIBANK) and the suffix is added only at fetch time.

Each trader-* skill folder carries its own copy of this file so every
folder stays standalone: copy one skill folder and it still runs.

Standard library only (Python 3.8+).
"""

import datetime as _dt
import gzip
import http.cookiejar
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
NA_WORDS = {"", "NA", "N/A", "NA.", "-", "NIL", "NULL", "NP", "NOT APPLICABLE"}


def _force_utf8_stdio():
    """The rupee sign must survive Windows consoles: write UTF-8, not cp1252."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if isinstance(stream, io.TextIOWrapper):
                stream.reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            pass


_force_utf8_stdio()


class IndiaError(Exception):
    pass


class IndiaHTTPError(IndiaError):
    def __init__(self, code, url):
        IndiaError.__init__(self, "HTTP %s for %s" % (code, url))
        self.code = code
        self.url = url


class NSEClient(object):
    """A cookie-carrying, browser-like session for www.nseindia.com.

    get_json(path, name=None) and get_text(url, name=None) read
    DIR/<name> instead of the network when the client was built with
    offline=DIR (name defaults to the last path segment, .json added)."""

    BASE = "https://www.nseindia.com"
    HEADERS = {
        "User-Agent": BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/",
    }

    def __init__(self, offline=None, timeout=30, pause=0.5, user_agent=None):
        self.offline = offline
        self.timeout = timeout
        self.pause = pause
        self._last = 0.0
        self._warmed = False
        self.headers = dict(self.HEADERS)
        if user_agent:
            self.headers["User-Agent"] = user_agent
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def _wait(self):
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()

    def _open(self, url, accept=None):
        headers = dict(self.headers)
        if accept:
            headers["Accept"] = accept
        self._wait()
        try:
            with self.opener.open(urllib.request.Request(url, headers=headers),
                                  timeout=self.timeout) as resp:
                data = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data
        except urllib.error.HTTPError as exc:
            raise IndiaHTTPError(exc.code, url)
        except urllib.error.URLError as exc:
            raise IndiaError("could not reach %s: %s" % (url, exc.reason))

    def warmup(self):
        """Load the home page so the session holds nsit/nseappid cookies."""
        try:
            self._open(self.BASE + "/")
            self._warmed = True
        except IndiaHTTPError as exc:
            raise IndiaError("NSE said HTTP %s on the warm-up request to %s. NSE "
                             "actively blocks bots on some networks; wait a minute "
                             "and retry, or use another price source and write "
                             "trader/prices.json yourself." % (exc.code, self.BASE))

    def _name_for(self, url):
        tail = urllib.parse.urlparse(url).path.rstrip("/").rsplit("/", 1)[-1] or "index"
        if "." not in tail:
            tail += ".json"
        return tail

    def _offline_read(self, url, name):
        path = os.path.join(self.offline, name or self._name_for(url))
        if not os.path.isfile(path):
            raise IndiaError("offline: no file %s for %s" % (path, url))
        with open(path, "rb") as fh:
            return fh.read()

    def get_text(self, url, name=None):
        """Text of a page, from DIR/<name> in offline mode."""
        if self.offline:
            return self._offline_read(url, name).decode("utf-8-sig", "replace")
        return self._open(url).decode("utf-8", "replace")

    def get_json(self, path, name=None, retries=1):
        """JSON from an API path (or full URL). Cookies are warmed first and
        refreshed once on a 401/403, which is how NSE boots scripts that
        race their session expiry."""
        url = path if path.startswith("http") else self.BASE + path
        if self.offline:
            return json.loads(self._offline_read(url, name).decode("utf-8-sig"))
        for attempt in range(retries + 1):
            if not self._warmed:
                self.warmup()
            try:
                data = self._open(url, accept="application/json, text/plain, */*")
                return json.loads(data.decode("utf-8"))
            except IndiaHTTPError as exc:
                if exc.code in (401, 403) and attempt < retries:
                    self._warmed = False
                    continue
                raise IndiaError("NSE said HTTP %s for %s. NSE blocks scripts without "
                                 "a warm browser session; wait a moment and retry."
                                 % (exc.code, url))
            except ValueError as exc:
                raise IndiaError("%s did not return JSON: %s" % (url, exc))
        raise IndiaError("could not read %s" % url)


# ---------------------------------------------------------------- tickers

def nse_symbol(symbol):
    """'reliance.NS', 'TCS-EQ', 'HDFC-BANK ' -> 'RELIANCE', 'TCS', 'HDFC-BANK'.

    The clean, suffix-free NSE symbol is what the trader/*.json files keep."""
    s = (symbol or "").strip().upper()
    s = re.sub(r"\.(NS|BO)$", "", s)
    s = re.sub(r"-EQ$", "", s)
    return s.strip()


def to_yf_ticker(symbol, exchange="NSE"):
    """Clean NSE/BSE symbol -> Yahoo Finance ticker with the .NS/.BO suffix.

    Any existing suffix is stripped first, so RELIANCE, RELIANCE.NS and
    RELIANCE-EQ all give RELIANCE.NS for exchange NSE (BSE gives .BO)."""
    s = nse_symbol(symbol)
    if not s:
        raise IndiaError("empty symbol")
    suffix = ".BO" if str(exchange).strip().upper() in ("BSE", "BO") else ".NS"
    return s + suffix


# ---------------------------------------------------------------- numbers

def clean_number(value):
    """'1,23,456.50', 123, 'NA', 'NP', '-' -> float or None (Indian grouping,
    rupee signs and percent signs tolerated)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().upper().replace(" ", "")
    if s in NA_WORDS:
        return None
    s = s.replace(",", "").replace("\u20b9", "").replace("RS.", "").replace("RE.", "")
    s = s.replace("%", "").replace("CR.", "").replace("CRORE", "")
    try:
        return float(s)
    except ValueError:
        return None


def indian_commas(x, paise=False):
    """12345678 -> '1,23,45,678' (Indian digit grouping)."""
    x = float(x)
    sign = "-" if x < -0.004 else ""
    whole = int(round(abs(x)))
    cents = ""
    if paise and abs(x - whole) >= 0.005:
        cents = ".%02d" % int(round(abs(x - whole) * 100))
    s = str(whole)
    if len(s) <= 3:
        return sign + s + cents
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return sign + ",".join(groups + [tail]) + cents


def inr(x, paise=False):
    """125000.5 -> 'â‚¹1,25,000' (or 'â‚¹1,25,000.50' with paise=True)."""
    return "\u20b9" + indian_commas(x, paise=paise)


def inr_crore(x):
    """â‚¹34375000 -> 'â‚¹3.44 cr' (a crore is 1e7 rupees)."""
    if x is None:
        return "-"
    return "\u20b9%.2f cr" % (float(x) / 1e7)


# ---------------------------------------------------------------- dates

MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6, "JUL": 7,
          "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


def to_dmy(d):
    """date -> 'DD-MM-YYYY', the format NSE's historical API parameters take."""
    if isinstance(d, _dt.datetime):
        d = d.date()
    return "%02d-%02d-%04d" % (d.day, d.month, d.year)


def parse_date(value):
    """'2026-10-21', '21-10-2026', '21-Oct-2026', '21 Oct 26' -> date, or None.

    Digit-digit-digit is read as day-month-year, the Indian convention."""
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    s = str(value or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ](\d{2,4})$", s)
    if m:
        mon = MONTHS.get(m.group(2)[:3].upper())
        if mon:
            return _mk(_yy(m.group(3)), mon, int(m.group(1)))
        return None
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})$", s)
    if m:
        return _mk(_yy(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def _yy(y):
    y = int(y)
    return y + 2000 if y < 100 else y


def _mk(year, month, day):
    try:
        return _dt.date(year, month, day)
    except ValueError:
        return None


# ================================================================ CRYPTO MODE

CRYPTO_KILLZONES_IST = [
    {"name": "ASIA_KZ", "start": (5, 30), "end": (8, 30)},
    {"name": "LONDON_KZ", "start": (12, 30), "end": (15, 30)},
    {"name": "NY_KZ", "start": (18, 0), "end": (21, 30)},
]

BINANCE_PAIR_MAP = {
    "BTC-INR": "BTCUSDT", "ETH-INR": "ETHUSDT", "SOL-INR": "SOLUSDT",
    "BNB-INR": "BNBUSDT", "XRP-INR": "XRPUSDT", "ADA-INR": "ADAUSDT",
    "DOGE-INR": "DOGEUSDT", "AVAX-INR": "AVAXUSDT", "LINK-INR": "LINKUSDT",
    "DOT-INR": "DOTUSDT",
}

_usdt_inr_cache = {"rate": None, "ts": 0.0}


def get_usdt_inr_rate(timeout=15):
    """Live USDT to INR conversion rate, cached for 5 minutes."""
    if _usdt_inr_cache["rate"] and (time.time() - _usdt_inr_cache["ts"]) < 300:
        return _usdt_inr_cache["rate"]
    try:
        url = "https://api.binance.com/api/v3/ticker/price?symbol=USDINR"
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        raw = urllib.request.urlopen(req, timeout=timeout).read().decode()
        rate = float(json.loads(raw)["price"])
    except Exception:
        try:
            url2 = ("https://query1.finance.yahoo.com/v8/finance/chart/USDINR=X"
                    "?interval=1m&range=1d")
            req2 = urllib.request.Request(url2, headers={"User-Agent": BROWSER_UA})
            raw2 = urllib.request.urlopen(req2, timeout=timeout).read().decode()
            d = json.loads(raw2)
            rate = float(d["chart"]["result"][0]["meta"]["regularMarketPrice"])
        except Exception:
            rate = _usdt_inr_cache["rate"] or 84.0
    _usdt_inr_cache["rate"] = rate
    _usdt_inr_cache["ts"] = time.time()
    return rate


def _binance_to_candles(klines, usdt_inr):
    out = []
    for k in klines:
        out.append({
            "timestamp": _dt.datetime.fromtimestamp(k[0] / 1000),
            "open": float(k[1]) * usdt_inr,
            "high": float(k[2]) * usdt_inr,
            "low": float(k[3]) * usdt_inr,
            "close": float(k[4]) * usdt_inr,
            "volume": float(k[5]),
        })
    return out


def _yahoo_crypto_candles(symbol, interval, limit):
    periods = {"1m": "1d", "5m": "5d", "15m": "5d", "1h": "30d", "1d": "3mo"}
    period = periods.get(interval, "5d")
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
           "?interval=%s&range=%s" % (symbol, interval, period))
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
    raw = urllib.request.urlopen(req, timeout=30).read().decode()
    data = json.loads(raw)
    r = data["chart"]["result"][0]
    ts, q = r["timestamp"], r["indicators"]["quote"][0]
    out = []
    for i in range(len(ts)):
        if q["open"][i] is None:
            continue
        out.append({
            "timestamp": _dt.datetime.fromtimestamp(ts[i]),
            "open": float(q["open"][i]), "high": float(q["high"][i]),
            "low": float(q["low"][i]), "close": float(q["close"][i]),
            "volume": float(q.get("volume", [0] * len(ts))[i] or 0),
        })
    return out[-limit:] if limit and len(out) > limit else out


def fetch_crypto_ohlcv(symbol, interval="5m", limit=500):
    """Fetch OHLCV candles for a crypto pair in INR.
    Primary: Binance klines * USDT-INR rate. Fallback: Yahoo Finance *-INR.
    The last candle may be unclosed (live)."""
    binance_pair = BINANCE_PAIR_MAP.get(symbol.upper())
    if binance_pair:
        try:
            usdt_inr = get_usdt_inr_rate()
            url = ("https://api.binance.com/api/v3/klines?symbol=%s"
                   "&interval=%s&limit=%d" % (binance_pair, interval, limit))
            req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
            raw = urllib.request.urlopen(req, timeout=20).read().decode()
            klines = json.loads(raw)
            candles = _binance_to_candles(klines, usdt_inr)
            if len(candles) >= 10:
                return candles
        except Exception:
            pass
    return _yahoo_crypto_candles(symbol, interval, limit)


def get_closed_candles(candles):
    """Strip the last (unclosed, still-forming) candle. Returns the closed
    subset for structural SMC/Kronos analysis. The caller keeps
    candles[-1]['close'] separately for hard SL/TP execution."""
    if not candles:
        return []
    now_ms = time.time()
    last = candles[-1]
    if last["timestamp"].timestamp() > now_ms - 5:
        return candles[:-1]
    return candles


def get_active_crypto_killzone(now=None):
    """The active crypto killzone in IST, or None."""
    if now is None:
        now = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=5, minutes=30)))
    h, m = now.hour, now.minute
    now_min = h * 60 + m
    for kz in CRYPTO_KILLZONES_IST:
        start = kz["start"][0] * 60 + kz["start"][1]
        end = kz["end"][0] * 60 + kz["end"][1]
        if start <= now_min < end:
            return kz["name"]
    return None


def is_crypto_market_open():
    """Crypto is 24/7. Always True."""
    return True
