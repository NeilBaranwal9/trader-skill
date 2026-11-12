import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

news = load("trader-news", "news")
DIR = os.path.join(FIX, "trader-news")
NOW = "2026-10-21T14:00:00+00:00"


def raw(name):
    with open(os.path.join(DIR, name), "rb") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = news.main(args)
    return code, out.getvalue(), err.getvalue()


def base(tmp, extra=()):
    tmp = getattr(tmp, "name", tmp)
    return list(extra) + ["--offline", DIR, "--now", NOW,
                          "--state", os.path.join(tmp, "state", "news.json"),
                          "--portfolio", os.path.join(tmp, "none.json"),
                          "--targets", os.path.join(tmp, "none.json")]


class Feeds(unittest.TestCase):
    def test_google_news_rss(self):
        items = news.parse_rss(raw("google-RELIANCE.xml"), "RELIANCE",
                              "Google News India")
        self.assertEqual(len(items), 4)
        first = items[0]
        self.assertEqual(first["title"],
                         "Reliance Industries Q2 results today: board to consider "
                         "September quarter numbers")
        self.assertEqual(first["time"], datetime.datetime(2026, 10, 21, 4, 5, 2,
                                                          tzinfo=datetime.timezone.utc))
        self.assertTrue(first["link"].startswith("https://"))
        self.assertTrue(first["id"].startswith("rss:"))

    def test_announcements_are_regulation_30_items(self):
        with open(os.path.join(DIR, "announcements-RELIANCE.json"), encoding="utf-8") as fh:
            items = news.parse_announcements(json.load(fh), "RELIANCE")
        self.assertEqual(len(items), 3)
        res = items[0]
        self.assertEqual(res["kind"], "announcement")
        self.assertEqual(res["source"], "NSE announcements")
        self.assertEqual(res["title"], "Financial Result")
        self.assertTrue(res["important"])
        self.assertTrue(res["id"].startswith("ann:RELIANCE|"))
        self.assertEqual(res["time"].isoformat(), "2026-10-20T18:30:00+00:00")
        self.assertEqual(res["time_precision"], "day")
        self.assertTrue(res["link"].endswith(".pdf"))
        div = items[1]
        self.assertEqual(div["title"], "Dividend")
        self.assertFalse(div["important"])

    def test_times(self):
        self.assertEqual(news.parse_time("Tue, 21 Oct 2026 04:05:02 GMT").hour, 4)
        self.assertEqual(news.parse_time("2026-10-21T05:15:00-04:00").hour, 9)
        self.assertIsNone(news.parse_time("soon"))


class Tagging(unittest.TestCase):
    def test_company_names_touch_holdings(self):
        items = news.parse_rss(raw("et-markets.xml"), "", "Economic Times Markets")
        watch = {"RELIANCE": "Reliance Industries", "TCS": "Tata Consultancy Services"}
        news.tag(items, watch)
        rally = next(i for i in items if "rallies" in i["title"])
        self.assertEqual(rally["touches"], ["RELIANCE"])
        self.assertIn("earnings", rally["tags"])
        tcs = news.parse_rss(raw("moneycontrol.xml"), "", "Moneycontrol")
        news.tag(tcs, watch)
        order = next(i for i in tcs if "Tata Consultancy Services" in i["title"])
        self.assertEqual(order["touches"], ["TCS"])

    def test_announcement_importance(self):
        with open(os.path.join(DIR, "announcements-TCS.json"), encoding="utf-8") as fh:
            items = news.parse_announcements(json.load(fh), "TCS")
        news.tag(items, {"TCS": "Tata Consultancy Services"})
        acq = items[0]
        self.assertTrue(acq["important"])
        self.assertIn("deal", acq["tags"])

    def test_dedupe_merges_the_same_story(self):
        a = news.parse_rss(raw("google-RELIANCE.xml"), "RELIANCE", "Google News India")
        b = news.parse_rss(raw("google-RELIANCE.xml"), "TCS", "Google News India")
        items = news.dedupe(news.tag(a + b, {"RELIANCE": None, "TCS": None}))
        self.assertEqual(len(items), 4)
        self.assertEqual(items[0]["touches"], ["RELIANCE", "TCS"])


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state", "news.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_24_hour_brief(self):
        code, out, err = run(base(self.tmp, ["--tickers", "RELIANCE", "TCS",
                                            "--hours", "24", "--json"]))
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        times = [i["time"] for i in data["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        # A date-only filing from the window's first IST day might fall in it.
        self.assertEqual(len(data["items"]), 10)
        code, out, _ = run(base(self.tmp, ["--tickers", "RELIANCE", "TCS",
                                           "--hours", "24"]))
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)

    def test_announcements_carry_the_important_mark(self):
        code, out, err = run(base(self.tmp, ["--tickers", "RELIANCE", "--hours", "24"]))
        self.assertEqual(code, 0, err)
        self.assertIn("! 2026-10-21 (time unknown)  RELIANCE", out)
        self.assertIn("Financial Result", out)
        self.assertIn("Not financial advice", out)
        self.assertNotIn("\u2014", out)

    def test_tickers_from_targets(self):
        targets = os.path.join(self.tmp.name, "targets.json")
        with open(targets, "w", encoding="utf-8") as fh:
            json.dump({"weights": [{"ticker": "TCS", "name": "Tata Consultancy Services",
                                    "weight": 100}]}, fh)
        args = base(self.tmp)
        args[args.index("--targets") + 1] = targets
        code, out, err = run(["--json", "--dry-run", "--hours", "24"] + args)
        self.assertEqual(code, 0, err)
        touches = {t for i in json.loads(out)["items"] for t in i["touches"]}
        self.assertEqual(touches, {"TCS"})
        self.assertFalse(os.path.exists(self.state))

    def test_no_announcements_mode(self):
        code, out, err = run(base(self.tmp, ["--tickers", "TCS", "--hours", "48",
                                             "--no-announcements", "--json"]))
        self.assertEqual(code, 0, err)
        kinds = {i["kind"] for i in json.loads(out)["items"]}
        self.assertEqual(kinds, {"headline"})

    def test_no_tickers_is_an_error(self):
        code, _, err = run(base(self.tmp))
        self.assertEqual(code, 2)
        self.assertIn("no tickers", err)

    def test_state_forgets_after_30_days(self):
        state = {"seen": {"old": "2026-09-01T00:00:00+00:00"}}
        now = news.parse_time(NOW)
        news.remember([], state, now)
        self.assertNotIn("old", state["seen"])
        self.assertEqual(state["last_check"], now.isoformat())


if __name__ == "__main__":
    unittest.main()
