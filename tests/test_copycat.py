import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import FIX, load

e13 = load("trader-copycat", "edgar13f")
DIR = os.path.join(FIX, "trader-copycat")
TODAY = datetime.date(2026, 10, 21)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = e13.main(args)
    return code, out.getvalue(), err.getvalue()


class Find(unittest.TestCase):
    def test_bundled_investors(self):
        hits = e13.find_bundled("damani")
        self.assertEqual([h["name"] for h in hits], ["Radhakishan S Damani"])
        self.assertIn("DAMANI SECURITIES", e13.client_patterns("damani"))
        rekha = e13.find_bundled("jhunjhunwala")[0]
        self.assertIn("RARE ENTERPRISES", rekha["clients"])
        mukul = e13.find_bundled("mukul agrawal")[0]
        self.assertEqual(mukul["name"], "Mukul Mahesh Agrawal")
        self.assertEqual(e13.find_bundled("nobody at all"), [])
        for investor in e13.load_investors():
            self.assertGreater(len(investor.get("clients", [])), 0)

    def test_raw_client_name_falls_back_to_substring(self):
        self.assertEqual(e13.client_patterns("LIFETIME WEALTH"), ["LIFETIME WEALTH"])
        self.assertTrue(e13.client_matches("LIFETIME WEALTH ADVISORS PVT LTD",
                                           e13.client_patterns("lifetime wealth")))
        self.assertFalse(e13.client_matches("OTHER CLIENT", e13.client_patterns("lifetime")))

    def test_find_cli(self):
        code, text, _ = run(["find", "kacholia"])
        self.assertEqual(code, 0)
        self.assertIn("Ashish Kacholia", text)
        self.assertIn("deals settle as", text)
        code, text, _ = run(["find", "zzzz"])
        self.assertEqual(code, 1)

    def test_symbol_names(self):
        self.assertEqual(e13.name_for("RELIANCE"), "Reliance Industries")
        self.assertEqual(e13.name_for("TCS"), "Tata Consultancy Services")
        self.assertEqual(e13.name_for("UNKNOWNXY"), "")


class Deals(unittest.TestCase):
    def test_bulk_deals_filtered_by_client(self):
        rows = e13.fetch_snapshot(e13.client_patterns("damani"), kinds=("bulk",),
                                  offline=DIR)
        rows += e13.fetch_historical(e13.client_patterns("damani"), TODAY - datetime.timedelta(days=30),
                                     TODAY, kind="bulk", offline=DIR)
        symbols, clients = e13.aggregate(rows)
        self.assertEqual(len(rows), 8)
        self.assertEqual([c["client"] for c in clients],
                         ["DAMANI SECURITIES AND FINANCE PVT LTD"])
        by = {s["symbol"]: s for s in symbols}
        self.assertEqual(by["RELIANCE"]["net"], 7968800.0)
        self.assertEqual(by["RELIANCE"]["net_qty"], 3200)
        self.assertEqual(by["VSTIND"]["net"], -350000.0)
        self.assertEqual(by["TCS"]["bought"], 2320600.0)
        self.assertNotIn("TITAN", by)

    def test_block_deals_come_from_the_snapshot(self):
        rows = e13.fetch_snapshot(e13.client_patterns("damani"), kinds=("block",),
                                  offline=DIR)
        symbols, _ = e13.aggregate(rows)
        self.assertEqual([s["symbol"] for s in symbols], ["TCS", "INFY"])
        self.assertEqual(symbols[0]["net"], 3280000.0)

    def test_noise_clients_are_filtered_out(self):
        rows = e13.fetch_snapshot(None, kinds=("bulk", "block"), offline=DIR)
        self.assertEqual(len(rows), 8)
        clients = {r["client"] for r in rows}
        self.assertIn("LIFETIME WEALTH ADVISORS PVT LTD", clients)
        self.assertIn("ACCELERATE BUY-SIDE LLP", clients)

    def test_bulk_cli_json(self):
        code, text, err = run(["bulk", "--client", "damani", "--days", "30",
                               "--to", "2026-10-21", "--offline", DIR, "--json"])
        self.assertEqual(code, 0, err)
        data = json.loads(text)
        self.assertEqual(data["window"], {"from": "2026-09-21", "to": "2026-10-21"})
        self.assertEqual(len(data["deals"]), 8)
        self.assertEqual([s["symbol"] for s in data["by_symbol"]],
                         ["RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "VSTIND"])
        self.assertIn("DAMANI", data["by_client"][0]["client"])

    def test_block_cli(self):
        code, text, _ = run(["block", "--client", "damani", "--days", "30",
                             "--to", "2026-10-21", "--offline", DIR])
        self.assertEqual(code, 0)
        self.assertIn("TCS", text)
        self.assertIn("block", text)

    def test_empty_window(self):
        code, out, _ = run(["bulk", "--client", "damani", "--from", "2026-01-05",
                            "--to", "2026-01-06", "--offline", DIR])
        self.assertEqual(code, 1)
        self.assertIn("No deals matched.", out)


class Copy(unittest.TestCase):
    def base(self, *extra):
        return ["copy", "damani", "--days", "30", "--to", "2026-10-21",
                "--offline", DIR] + list(extra)

    def test_copy_writes_the_reel_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "trader", "targets.json")
            code, text, err = run(self.base("--top", "5", "--out", out))
            self.assertEqual(code, 0, err)
            with open(out, encoding="utf-8") as fh:
                t = json.load(fh)
        self.assertEqual(t["as_of"], "2026-10-21")
        self.assertEqual(t["investor"], "Radhakishan S Damani")
        self.assertIn("NSE bulk and block deals", t["source"])
        self.assertEqual([w["ticker"] for w in t["weights"]],
                         ["RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY"])
        self.assertEqual([w["weight"] for w in t["weights"]],
                         [34.1, 23.97, 17.97, 13.69, 10.27])
        self.assertAlmostEqual(sum(w["weight"] for w in t["weights"]), 100.0, delta=0.02)
        self.assertEqual(t["weights"][0]["value_inr"], 7968800.0)
        self.assertEqual(t["weights"][0]["shares"], 3200)
        self.assertEqual(t["weights"][0]["name"], "Reliance Industries")
        self.assertEqual(t["skipped"], [{"ticker": "VSTIND",
                                         "why": "net seller in the window"}])
        self.assertTrue(any("no 13F" in c for c in t["caveats"]))
        self.assertIn("wrote", text)

    def test_dry_run_prints_without_writing(self):
        code, text, _ = run(self.base("--dry-run"))
        self.assertEqual(code, 0)
        self.assertIn('"ticker": "RELIANCE"', text)

    def test_top_two_renormalise(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "targets.json")
            code, _, err = run(self.base("--top", "2", "--out", out))
            self.assertEqual(code, 0, err)
            with open(out, encoding="utf-8") as fh:
                t = json.load(fh)
        self.assertEqual([w["ticker"] for w in t["weights"]], ["RELIANCE", "TCS"])
        self.assertEqual([w["weight"] for w in t["weights"]], [58.73, 41.27])
        self.assertEqual(len(t["skipped"]), 4)
        self.assertTrue(any(s["why"] == "outside the top 2" for s in t["skipped"]))

    def test_exclude_and_min_pct(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "targets.json")
            code, _, err = run(self.base("--exclude", "TCS", "--out", out))
            self.assertEqual(code, 0, err)
            with open(out, encoding="utf-8") as fh:
                t = json.load(fh)
        self.assertEqual([w["ticker"] for w in t["weights"]],
                         ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY"])
        self.assertTrue(any(s["why"] == "excluded by you" for s in t["skipped"]))
        code, text, _ = run(self.base("--min-pct", "20", "--dry-run", "--json"))
        kept = [w["ticker"] for w in json.loads(text)["weights"]]
        self.assertEqual(kept, ["RELIANCE", "TCS"])

    def test_a_net_seller_cannot_be_copied(self):
        rows = [{"symbol": "VSTIND", "client": "X", "kind": "bulk",
                 "side": "sell", "date": TODAY, "quantity": 10, "price": 350.0,
                 "value": 3500.0}]
        symbols, _ = e13.aggregate(rows)
        with self.assertRaises(e13.IndiaError):
            e13.copy_weights(symbols)


class Shareholdings(unittest.TestCase):
    def test_the_regulation_31_pattern(self):
        h = e13.fetch_shareholdings("RELIANCE", offline=DIR)
        self.assertEqual(h["company"], "Reliance Industries Limited")
        self.assertEqual(h["as_of"], "30-Sep-2026")
        self.assertEqual(h["buckets"], {"promoters": 50.29, "fii": 22.10,
                                        "dii": 16.02, "government": 0.0,
                                        "public": 11.59})
        self.assertEqual(len(h["rows"]), 6)
        code, text, _ = run(["holdings", "RELIANCE", "--offline", DIR])
        self.assertEqual(code, 0)
        self.assertIn("Promoters (incl. promoter group)", text)
        self.assertIn("50.29", text)
        self.assertIn("Regulation 31", text)

    def test_tcs_and_a_missing_symbol(self):
        h = e13.fetch_shareholdings("TCS", offline=DIR)
        self.assertEqual(h["buckets"]["promoters"], 71.80)
        with self.assertRaises(e13.IndiaError):
            e13.fetch_shareholdings("ZZZZ", offline=DIR)
        code, _, err = run(["holdings", "ZZZZ", "--offline", DIR])
        self.assertEqual(code, 2)
        self.assertIn("no shareholding pattern", err)

    def test_non_promoter_rows_are_public(self):
        self.assertEqual(e13.bucket_for("Non-Promoter Non-Institutional Shareholders"),
                         "public")
        self.assertEqual(e13.bucket_for("Promoters"), "promoters")
        self.assertEqual(e13.bucket_for("Promoter Group"), "promoters")
        self.assertEqual(e13.bucket_for("Foreign Portfolio Investors"), "fii")
        self.assertEqual(e13.bucket_for("Mutual Funds"), "dii")
        self.assertEqual(e13.bucket_for("Insurance Companies (incl. LIC)"), "dii")
        self.assertEqual(e13.bucket_for("Government"), "government")


if __name__ == "__main__":
    unittest.main()
