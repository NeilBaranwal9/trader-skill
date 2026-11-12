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
import math
import os
import re
import sys
import time
import tempfile
from decimal import Decimal, ROUND_HALF_UP
import urllib.error
import urllib.parse
import urllib.request

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
NA_WORDS = {"", "NA", "N/A", "NA.", "-", "NIL", "NULL", "NP", "NOT APPLICABLE"}
IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))


def atomic_write_json(path, document):
    """Replace one JSON document only after a complete, finite serialization.

    This prevents torn files; callers still need one writer for a shared ledger.
    """
    payload = json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    path = os.path.abspath(os.fspath(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".trader-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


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
        gap = time.monotonic() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.monotonic()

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
        except (TimeoutError, OSError) as exc:
            raise IndiaError("could not read %s: %s" % (url, exc)) from exc

    def warmup(self):
        """Load the home page so the session holds nsit/nseappid cookies."""
        try:
            self._open(self.BASE + "/")
            self._warmed = True
        except IndiaHTTPError as exc:
            raise IndiaError("NSE said HTTP %s on the warm-up request to %s. NSE "
                             "actively blocks bots on some networks; wait a minute "
                             "and retry, or use an identified alternative quote "
                             "source with its timestamps." % (exc.code, self.BASE))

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
            try:
                return json.loads(self._offline_read(url, name).decode("utf-8-sig"))
            except (ValueError, UnicodeError) as exc:
                raise IndiaError("offline response is not valid JSON for %s" % url) from exc
        is_nse = urllib.parse.urlparse(url).hostname == "www.nseindia.com"
        for attempt in range(retries + 1):
            if is_nse and not self._warmed:
                self.warmup()
            try:
                data = self._open(url, accept="application/json, text/plain, */*")
                return json.loads(data.decode("utf-8"))
            except IndiaHTTPError as exc:
                if is_nse and exc.code in (401, 403) and attempt < retries:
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
    indices = {"NIFTY": "^NSEI", "NIFTY50": "^NSEI", "NIFTY 50": "^NSEI",
               "BANKNIFTY": "^NSEBANK", "NIFTY BANK": "^NSEBANK", "SENSEX": "^BSESN"}
    if s in indices:
        return indices[s]
    if s.startswith("^"):
        return s
    if str(exchange).strip().upper() not in ("NSE", "NS", "BSE", "BO"):
        raise IndiaError("unsupported exchange: %s" % exchange)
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
        try:
            result = float(value)
            return result if math.isfinite(result) else None
        except OverflowError:
            return None
    s = str(value).strip().upper().replace(" ", "")
    if s in NA_WORDS:
        return None
    s = s.replace(",", "").replace("\u20b9", "").replace("RS.", "").replace("RE.", "")
    s = s.replace("%", "").replace("CR.", "").replace("CRORE", "")
    try:
        result = float(s)
        return result if math.isfinite(result) else None
    except ValueError:
        return None


def indian_commas(x, paise=False):
    """12345678 -> '1,23,45,678' (Indian digit grouping)."""
    value = clean_number(x)
    if value is None:
        raise IndiaError("money must be a finite number")
    rounded = Decimal(str(abs(value))).quantize(Decimal("0.01" if paise else "1"), rounding=ROUND_HALF_UP)
    whole = int(rounded)
    sign = "-" if value < 0 and rounded else ""
    fraction = int((rounded - whole) * 100)
    cents = ".%02d" % fraction if paise and fraction else ""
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
    """USD/INR proxy for USDT conversion, cached for five minutes.

    USDT is assumed to track USD; this is not an executable USDT/INR quote.
    Missing/stale FX raises IndiaError instead of inventing an exchange rate.
    """
    if _usdt_inr_cache["rate"] and (time.time() - _usdt_inr_cache["ts"]) < 300:
        return _usdt_inr_cache["rate"]
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/USDINR=X?interval=1d&range=5d"
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=timeout) as response:
            meta = json.load(response)["chart"]["result"][0]["meta"]
        rate = clean_number(meta.get("regularMarketPrice"))
        quoted_at = clean_number(meta.get("regularMarketTime"))
        if rate is None or rate <= 0 or quoted_at is None or not -300 <= time.time() - quoted_at <= 4 * 86400:
            raise IndiaError("USD/INR proxy is invalid or more than four days old")
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise IndiaError("USD/INR proxy unavailable: %s" % exc) from exc
    _usdt_inr_cache["rate"] = rate
    _usdt_inr_cache["ts"] = time.time()
    _usdt_inr_cache["quote_time"] = quoted_at
    _usdt_inr_cache["source"] = "Yahoo USDINR=X; assumes USDT=USD"
    return rate


def _binance_to_candles(klines, usdt_inr):
    if clean_number(usdt_inr) is None or usdt_inr <= 0:
        raise IndiaError("invalid FX rate")
    out = []
    for k in klines:
        values = [clean_number(v) for v in k[1:6]]
        if len(values) != 5 or any(v is None for v in values):
            continue
        o, h, l, c, volume = values
        if min(o, h, l, c) <= 0 or l > min(o, c) or h < max(o, c) or volume < 0:
            continue
        out.append({
            "timestamp": _dt.datetime.fromtimestamp(k[0] / 1000, IST),
            "close_time": _dt.datetime.fromtimestamp((k[6] + 1) / 1000, IST),
            "is_closed": (k[6] + 1) / 1000 <= time.time(),
            "open": o * usdt_inr, "high": h * usdt_inr,
            "low": l * usdt_inr, "close": c * usdt_inr, "volume": volume,
            "source": "binance", "currency": "INR",
            "fx_rate": usdt_inr, "fx_source": "Yahoo USDINR=X; assumes USDT=USD",
            "fx_quote_time": _usdt_inr_cache.get("quote_time"),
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
    if r.get("meta", {}).get("currency") != "INR":
        raise IndiaError("Yahoo crypto response has no verified INR currency")
    ts, q = r["timestamp"], r["indicators"]["quote"][0]
    out = []
    for i in range(len(ts)):
        values = [clean_number(q.get(key, [None] * len(ts))[i]) for key in ("open", "high", "low", "close")]
        if any(v is None or v <= 0 for v in values):
            continue
        o, h, l, c = values
        if l > min(o, c) or h < max(o, c):
            continue
        close_time = _dt.datetime.fromtimestamp(ts[i] + interval_seconds(interval), IST)
        out.append({
            "timestamp": _dt.datetime.fromtimestamp(ts[i], IST),
            "close_time": close_time, "is_closed": close_time.timestamp() <= time.time(),
            "open": o, "high": h, "low": l, "close": c,
            "volume": max(0.0, clean_number(q.get("volume", [0] * len(ts))[i]) or 0),
            "source": "yahoo", "currency": r.get("meta", {}).get("currency", "INR"),
        })
    return out[-limit:] if limit and len(out) > limit else out


def fetch_crypto_ohlcv(symbol, interval="5m", limit=500):
    """Fetch OHLCV candles for a crypto pair in INR.
    Primary: Binance klines * USDT-INR rate. Fallback: Yahoo Finance *-INR.
    The last candle may be unclosed (live)."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10000:
        raise IndiaError("limit must be an integer between 1 and 10000")
    interval_seconds(interval)
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]+-INR", symbol):
        raise IndiaError("crypto symbol must be an INR pair such as BTC-INR")
    binance_pair = BINANCE_PAIR_MAP.get(symbol)
    failure = None
    if binance_pair:
        try:
            usdt_inr = get_usdt_inr_rate()
            klines, end_time = [], None
            while len(klines) < limit:
                size = min(1000, limit - len(klines))
                params = {"symbol": binance_pair, "interval": interval, "limit": size}
                if end_time is not None:
                    params["endTime"] = end_time
                url = "https://api.binance.com/api/v3/klines?" + urllib.parse.urlencode(params)
                req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
                with urllib.request.urlopen(req, timeout=20) as response:
                    batch = json.load(response)
                if not isinstance(batch, list):
                    raise IndiaError("Binance did not return candle data")
                if not batch:
                    break
                if klines and batch[-1][0] >= klines[0][0]:
                    raise IndiaError("Binance candle pagination did not move backward")
                klines = batch + klines
                end_time = batch[0][0] - 1
                if len(batch) < size:
                    break
                if len(klines) < limit:
                    time.sleep(0.2)
            candles = _binance_to_candles(klines, usdt_inr)
            if candles:
                return candles
        except (IndiaError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            failure = str(exc)
    candles = _yahoo_crypto_candles(symbol, interval, limit)
    if failure:
        for candle in candles:
            candle["source_warning"] = "Binance unavailable; Yahoo fallback: " + failure
    return candles


def interval_seconds(interval):
    """Fixed candle duration; calendar months require explicit close times."""
    match = re.fullmatch(r"([1-9]\d*)(s|m|h|d|w)", str(interval))
    if not match:
        raise IndiaError("unsupported fixed candle interval: %s" % interval)
    return int(match[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[match[2]]


def get_closed_candles(candles, interval=None, now=None):
    """Return completed bars, honoring explicit flags or close timestamps.

    Legacy naive timestamps mean IST. Without metadata, infer the shortest
    positive spacing (so an overnight/weekend gap cannot become a duration).
    A singleton with no duration or completion evidence is omitted.
    """
    if not candles:
        return []
    def epoch(value):
        if isinstance(value, str):
            value = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (value if value.tzinfo else value.replace(tzinfo=IST)).timestamp()
    current = time.time() if now is None else (epoch(now) if isinstance(now, (_dt.datetime, str)) else float(now))
    duration = interval_seconds(interval) if interval else None
    if duration is None and len(candles) > 1:
        gaps = [epoch(b["timestamp"]) - epoch(a["timestamp"]) for a, b in zip(candles, candles[1:])]
        duration = min((gap for gap in gaps if gap > 0), default=None)
    result = []
    for candle in candles:
        explicit = candle.get("is_closed")
        if explicit is True:
            result.append(candle)
        elif explicit is False:
            continue
        elif candle.get("close_time") is not None:
            if epoch(candle["close_time"]) <= current:
                result.append(candle)
        elif duration is not None and epoch(candle["timestamp"]) + duration <= current:
            result.append(candle)
    return result


def get_active_crypto_killzone(now=None):
    """The active crypto killzone in IST, or None."""
    if now is None:
        now = _dt.datetime.now(IST)
    elif now.tzinfo is not None:
        now = now.astimezone(IST)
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
