"""Offline cases for quotes, candle finality, FX provenance and durable writes."""
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from _load import load

utils = load("trader-alerts", "trader_india_utils")
alerts = load("trader-alerts", "alerts")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


class Numbers(unittest.TestCase):
    def test_nonfinite_and_boolean_numbers_are_missing(self):
        for value in (True, False, float("nan"), float("inf"), "-inf", "NaN", 10 ** 400):
            self.assertIsNone(utils.clean_number(value))
        self.assertEqual(utils.clean_number("1,23,456.75"), 123456.75)

    def test_indian_money_rounds_once_and_keeps_the_sign(self):
        for value, expected in ((123456.75, "1,23,456.75"), (-123456.75, "-1,23,456.75"),
                                (99.999, "100"), (0.05, "0.05"), (1.005, "1.01")):
            self.assertEqual(utils.indian_commas(value, paise=True), expected)

    def test_index_symbols_are_not_equity_tickers(self):
        self.assertEqual(utils.to_yf_ticker("BANKNIFTY"), "^NSEBANK")
        self.assertEqual(utils.to_yf_ticker("NIFTY 50"), "^NSEI")
        self.assertEqual(utils.to_yf_ticker("^NSEI"), "^NSEI")
        self.assertIn("symbol=M%26M", alerts.nse_url("M&M-EQ"))
        self.assertIn("M%26M.NS", alerts.yahoo_url("M&M"))


class Candles(unittest.TestCase):
    def test_five_minute_bar_is_not_closed_after_five_seconds(self):
        start = dt.datetime(2026, 11, 12, 10, 0, tzinfo=IST)
        bars = [{"timestamp": start - dt.timedelta(minutes=5)}, {"timestamp": start}]
        self.assertEqual(utils.get_closed_candles(bars, now=start + dt.timedelta(minutes=1)), bars[:1])
        self.assertEqual(utils.get_closed_candles(bars, now=start + dt.timedelta(minutes=5)), bars)

    def test_explicit_complete_bar_is_not_dropped(self):
        bar = {"timestamp": dt.datetime(2026, 11, 12, 10, 0, tzinfo=IST), "is_closed": True}
        self.assertEqual(utils.get_closed_candles([bar]), [bar])
        bar["is_closed"] = False
        self.assertEqual(utils.get_closed_candles([bar]), [])

    def test_unknown_singleton_is_not_assumed_complete(self):
        self.assertEqual(utils.get_closed_candles([{"timestamp": dt.datetime(2020, 1, 1)}]), [])

    def test_naive_timestamps_mean_ist(self):
        bar = {"timestamp": dt.datetime(2026, 11, 12, 10)}
        now = dt.datetime(2026, 11, 12, 4, 34, tzinfo=dt.timezone.utc)
        self.assertEqual(utils.get_closed_candles([bar], interval="5m", now=now), [])

    def test_binance_retains_provider_close_time(self):
        bar = [0, "100", "102", "99", "101", "5", 299999]
        result = utils._binance_to_candles([bar], 85)[0]
        self.assertEqual(result["close_time"].timestamp(), 300)
        self.assertIsNotNone(result["timestamp"].tzinfo)
        self.assertEqual(result["close"], 8585)
        self.assertIn("assumes USDT=USD", result["fx_source"])

    def test_missing_fx_does_not_fabricate_84_rupees(self):
        with patch.dict(utils._usdt_inr_cache, {"rate": None, "ts": 0}, clear=True):
            with patch.object(utils.urllib.request, "urlopen", side_effect=OSError("offline")):
                with self.assertRaises(utils.IndiaError):
                    utils.get_usdt_inr_rate()

    def test_crypto_fallback_cannot_mislabel_usd_as_inr(self):
        response = {"chart": {"result": [{"meta": {"currency": "USD"}}]}}
        with patch.object(utils.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())):
            with self.assertRaises(utils.IndiaError):
                utils._yahoo_crypto_candles("BTC-INR", "5m", 10)

    def test_binance_context_is_paginated_within_provider_limit(self):
        requests = []
        def response(request, **kwargs):
            from urllib.parse import parse_qs, urlparse
            params = parse_qs(urlparse(request.full_url).query)
            size = int(params["limit"][0])
            requests.append(params)
            end = int(params.get("endTime", [300000 * 2000 - 1])[0]) // 300000
            start = end - size + 1
            return io.BytesIO(json.dumps([[i * 300000, "100", "102", "99", "101", "5", (i + 1) * 300000 - 1]
                                         for i in range(start, end + 1)]).encode())
        with patch.object(utils, "get_usdt_inr_rate", return_value=85), patch.object(utils.urllib.request, "urlopen", side_effect=response), patch.object(utils.time, "sleep"):
            result = utils.fetch_crypto_ohlcv("BTC-INR", limit=1500)
        self.assertEqual(len(result), 1500)
        self.assertEqual([int(x["limit"][0]) for x in requests], [1000, 500])
        self.assertEqual(len({x["timestamp"] for x in result}), 1500)


class Alerts(unittest.TestCase):
    def test_unknown_calendar_never_confirms_open(self):
        status = alerts.market_status(alerts.parse_now("2028-03-01T10:00"))
        self.assertFalse(status["open"])
        self.assertNotIn("next_open", status)

    def test_aware_time_is_converted_before_ist_is_applied(self):
        now = dt.datetime(2026, 11, 12, 10, tzinfo=IST)
        self.assertEqual(alerts.to_ist(now), dt.datetime(2026, 11, 12, 10))

    def test_invalid_thresholds_fail(self):
        for value in (True, float("inf"), float("nan"), 0, -1):
            with self.assertRaises(alerts.AlertError):
                alerts.validate({"symbol": "TCS", "type": "above", "price": value})
        with self.assertRaises(alerts.AlertError):
            alerts.validate({"symbol": "TCS", "type": "pct_move", "pct": 1, "direction": "sideways"})

    def test_bad_provider_number_is_not_a_quote(self):
        for price in (0, "NaN", "inf", -1):
            with self.assertRaises(alerts.AlertError):
                alerts.parse_nse_quote({"priceInfo": {"lastPrice": price}}, "TCS")

    def test_nse_time_is_normalized_to_utc(self):
        q = alerts.parse_nse_quote({"priceInfo": {"lastPrice": "1,234.50"},
                                    "metadata": {"lastUpdateTime": "12-Nov-2026 10:00:00"}}, "TCS")
        self.assertEqual(q["time"], "2026-11-12T04:30:00Z")
        self.assertEqual(q["price"], 1234.5)

    def test_missing_previous_close_does_not_use_open_as_daily_return(self):
        now = alerts.parse_now("2026-11-12T10:00")
        status = alerts.market_status(now)
        rings, _ = alerts.evaluate([{"symbol": "TCS.NS", "type": "pct_move", "pct": 1}],
                                   {"TCS": {"price": 110, "open": 100}}, status, {}, now)
        self.assertEqual(rings, [])

    def test_nse_source_rejects_bse_instruments(self):
        quotes, errors = alerts.get_quotes(["TCS"], source="nse", exchange="BSE")
        self.assertFalse(quotes)
        self.assertTrue(errors)

    def test_daily_alert_deduplicates_in_ist_after_midnight(self):
        now = alerts.parse_now("2026-11-12T01:00")
        status = alerts.market_status(now)
        rule = {"symbol": "TCS", "type": "pct_move", "pct": 1}
        quotes = {"TCS": {"price": 110, "prev_close": 100}}
        rings, state = alerts.evaluate([rule], quotes, status, {}, now)
        self.assertEqual(len(rings), 1)
        self.assertEqual(alerts.evaluate([rule], quotes, status, state, now)[0], [])

    def test_implicit_rule_ids_keep_different_thresholds_separate(self):
        now = alerts.parse_now("2026-11-12T10:00")
        rules = [{"symbol": "TCS", "type": "above", "price": p} for p in (100, 105)]
        rings, _ = alerts.evaluate(rules, {"TCS": {"price": 110}}, alerts.market_status(now), {}, now)
        self.assertEqual(len(rings), 2)

    def test_quote_merge_preserves_old_per_symbol_freshness(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "prices.json")
            first = dt.datetime(2026, 11, 11, 5)
            second = dt.datetime(2026, 11, 12, 5)
            alerts.write_prices(path, {"TCS": {"price": 100, "time": "2026-11-11T05:00:00Z"}}, first, "yahoo")
            result = alerts.write_prices(path, {"INFY": {"price": 200}}, second, "yahoo")
            self.assertEqual(result["detail"]["TCS"]["fetched_at"], "2026-11-11T05:00:00Z")


class Persistence(unittest.TestCase):
    def test_failed_serialization_preserves_original_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            utils.atomic_write_json(path, {"cash": 100})
            with self.assertRaises(ValueError):
                utils.atomic_write_json(path, {"cash": float("nan")})
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh), {"cash": 100})

    def test_corrupt_price_cache_is_not_silently_erased(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "prices.json")
            with open(path, "w") as fh:
                fh.write("{broken")
            with self.assertRaises(alerts.AlertError):
                alerts.write_prices(path, {"TCS": {"price": 100}}, dt.datetime(2026, 11, 12), "yahoo")


if __name__ == "__main__":
    unittest.main()
