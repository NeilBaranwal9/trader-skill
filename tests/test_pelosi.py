import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import FIX, load

ptr = load("trader-pelosi", "ptr")
DIR = os.path.join(FIX, "trader-pelosi")
TODAY = datetime.date(2026, 10, 21)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ptr.main(args)
    return code, out.getvalue(), err.getvalue()


def load_rows(**kw):
    offline = kw.pop("offline", DIR)
    return ptr.load_pit(TODAY - datetime.timedelta(days=kw.pop("days", 90)), TODAY,
                        offline=offline)


class Rows(unittest.TestCase):
    def test_parse_the_pit_feed(self):
        rows = load_rows()
        self.assertEqual(len(rows), 9)
        rel = next(r for r in rows if r["symbol"] == "RELIANCE"
                   and r["person_category"] == "Promoter Group")
        self.assertEqual(rel["date"], "2026-10-20")
        self.assertEqual(rel["side"], "buy")
        self.assertTrue(rel["market_deal"])
        self.assertEqual(rel["shares"], 50000.0)
        self.assertEqual(rel["value_inr"], 125000000.0)
        self.assertEqual(rel["person"], "Reliance Ventures Holdings Ltd")
        self.assertTrue(rel["id"].startswith("pit|RELIANCE|2026-10-20|"))
        esop = next(r for r in rows if r["mode"] == "ESOP Allotment")
        self.assertFalse(esop["market_deal"])

    def test_dates_sort_newest_first(self):
        self.assertEqual([r["date"] for r in load_rows()],
                         sorted([r["date"] for r in load_rows()], reverse=True))

    def test_side_and_intraday_modes(self):
        rows = load_rows()
        self.assertEqual(next(r for r in rows if r["mode"] == "Market Sale")["side"],
                         "sell")
        self.assertEqual(next(r for r in rows if r["mode"] == "Pledge Creation")["side"],
                         None)

    def test_sast_rows(self):
        rows = ptr.load_sast(offline=DIR)
        self.assertEqual([r["symbol"] for r in rows], ["TITAN", "TATAPOWER"])
        self.assertEqual(rows[0]["acquirer"], "Tata Sons Private Limited")
        self.assertEqual(rows[0]["value_inr"], 15300000000.0)
        self.assertTrue(rows[0]["id"].startswith("sast|TITAN|"))


class Select(unittest.TestCase):
    def test_market_deals_only_by_default(self):
        rows = ptr.select(load_rows())
        self.assertTrue(all(r["market_deal"] for r in rows))
        self.assertEqual(len(rows), 6)
        modes = {r["mode"] for r in rows}
        self.assertNotIn("ESOP Allotment", modes)
        self.assertNotIn("Off Market Purchase", modes)
        self.assertNotIn("Pledge Creation", modes)

    def test_all_modes(self):
        rows = ptr.select(load_rows(), all_modes=True)
        self.assertEqual(len(rows), 9)

    def test_by_symbol_and_category(self):
        rows = ptr.select(load_rows(), symbols=["RELIANCE"])
        self.assertEqual({r["symbol"] for r in rows}, {"RELIANCE"})
        rows = ptr.select(load_rows(), categories=["promoters"])
        self.assertEqual({r["person_category"] for r in rows},
                         {"Promoters", "Promoter Group"})

    def test_since(self):
        rows = ptr.select(load_rows(), since=datetime.date(2026, 10, 1))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(r["date"] >= "2026-10-01" for r in rows))


class Cli(unittest.TestCase):
    def test_index(self):
        code, text, _ = run(["index", "--offline", DIR, "--to", "2026-10-21"])
        self.assertEqual(code, 0)
        self.assertIn("2026-10-20  RELIANCE", text)
        self.assertIn("Market Purchase", text)
        self.assertIn("SEBI PIT Regulation 7(2)", text)
        self.assertNotIn("ESOP", text)

    def test_index_filters(self):
        code, text, _ = run(["index", "--offline", DIR, "--to", "2026-10-21",
                             "--symbol", "TITAN"])
        self.assertEqual(code, 0)
        self.assertIn("Rekha R Jhunjhunwala", text)
        self.assertNotIn("RELIANCE", text)
        code, text, _ = run(["index", "--offline", DIR, "--to", "2026-10-21",
                             "--person-category", "KMP", "--all-modes"])
        self.assertIn("ESOP Allotment", text)

    def test_index_watchlist_flag(self):
        pf = os.path.join(DIR, "nope.json")
        code, text, _ = run(["index", "--offline", DIR, "--to", "2026-10-21",
                             "--symbol", "TITAN", "--tickers", "TITAN"])
        self.assertIn("<- TITAN is on your list", text)

    def test_index_no_matches(self):
        code, _, err = run(["index", "--offline", DIR, "--to", "2026-10-21",
                            "--symbol", "ZZZZ"])
        self.assertEqual(code, 1)

    def test_parse_saved_json(self):
        code, text, _ = run(["parse", os.path.join(DIR, "corporates-pit.json"),
                             "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(text)
        self.assertEqual(len(rows), 6)

    def test_sast_cli(self):
        code, text, _ = run(["sast", "--offline", DIR, "--to", "2026-10-21"])
        self.assertEqual(code, 0)
        self.assertIn("Tata Sons Private Limited", text)
        self.assertIn("Regulation 29", text)


class NewSinceLastCheck(unittest.TestCase):
    def base(self, tmp, extra=()):
        return ["new", "--offline", DIR, "--to", "2026-10-21", "--today", "2026-10-21",
                "--state", os.path.join(tmp, "state", "pelosi.json"),
                "--portfolio", os.path.join(tmp, "none.json")] + list(extra)

    def test_first_run_shows_the_last_45_days_then_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = run(self.base(tmp))
            self.assertEqual(code, 0)
            self.assertIn("Market Purchase, on 2026-10-20", out)
            self.assertIn("Reliance Ventures Holdings Ltd", out)
            self.assertIn("Rekha R Jhunjhunwala", out)
            self.assertNotIn("2026-07-30", out)
            with open(os.path.join(tmp, "state", "pelosi.json"), encoding="utf-8") as fh:
                state = json.load(fh)
            self.assertEqual(len(state["seen"]), 6)
            code, out, _ = run(self.base(tmp))
            self.assertEqual(code, 1)
            self.assertIn("Nothing new", out)

    def test_new_filing_alerts_once(self):
        rows = ptr.select(load_rows())
        state = {"seen": [], "last_check": "2026-10-01T09:00:00"}
        fresh = ptr.new_since(rows, state, TODAY)
        self.assertEqual(len(fresh), 6)
        state["seen"] = [r["id"] for r in rows]
        self.assertEqual(ptr.new_since(rows, state, TODAY), [])

    def test_dry_run_keeps_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            run(self.base(tmp, ["--dry-run"]))
            self.assertFalse(os.path.exists(os.path.join(tmp, "state")))

    def test_watchlist_flags_a_held_symbol(self):
        with tempfile.TemporaryDirectory() as tmp:
            pf = os.path.join(tmp, "portfolio.json")
            with open(pf, "w", encoding="utf-8") as fh:
                json.dump({"cash": 0, "positions": [{"ticker": "TITAN", "shares": 5}]},
                          fh)
            code, out, _ = run(self.base(tmp, ["--portfolio", pf]))
            self.assertEqual(code, 0)
            self.assertIn("<- TITAN is on your list", out)


if __name__ == "__main__":
    unittest.main()
