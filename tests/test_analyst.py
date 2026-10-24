import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

facts = load("trader-analyst", "facts")
DIR = os.path.join(FIX, "trader-analyst")


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = facts.main(args)
    return code, out.getvalue(), err.getvalue()


class Quarters(unittest.TestCase):
    def test_quarter_end_parsing(self):
        self.assertEqual(facts.quarter_end("Sep 2026").isoformat(), "2026-09-30")
        self.assertEqual(facts.quarter_end("Mar 2026").isoformat(), "2026-03-31")
        self.assertEqual(facts.quarter_end("30-Sep-2026").isoformat(), "2026-09-30")
        self.assertEqual(facts.quarter_end("2026-09-30").isoformat(), "2026-09-30")
        self.assertEqual(facts.quarter_end("Feb 2024").isoformat(), "2024-02-29")
        self.assertIsNone(facts.quarter_end("Q3 FY26"))

    def test_nse_rows_are_in_inr(self):
        r = facts.analyse(facts.parse_nse_results(
            json.load(open(os.path.join(DIR, "results-RELIANCE.json"),
                           encoding="utf-8"))), quarters=1)
        row = r["rows"][0]
        self.assertEqual(row["end"], "2026-09-30")
        self.assertEqual(row["revenue"], 254000.0 * facts.CRORE)
        self.assertEqual(row["operating_profit"], 254000.0 * 18.0 / 100 * facts.CRORE)
        self.assertEqual(row["net_income"], 20500.0 * facts.CRORE)
        self.assertEqual(row["eps"], 15.10)
        self.assertEqual(row["opm_pct"], 18.0)


class Reliance(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(DIR, "results-RELIANCE.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        self.quarters = facts.parse_nse_results(data)
        self.r = facts.analyse(self.quarters, quarters=8, name="Reliance Industries Limited",
                               symbol="RELIANCE")

    def test_the_latest_quarter(self):
        q = self.r["rows"][0]
        self.assertEqual(q["end"], "2026-09-30")
        self.assertEqual(q["period"], "Sep 2026")
        self.assertEqual(q["revenue"], 254000.0 * facts.CRORE)
        self.assertEqual(q["revenue_yoy"], 16.5)
        self.assertEqual(q["net_income_yoy"], 16.5)
        self.assertEqual(q["eps_yoy"], 16.2)
        self.assertEqual(q["opm_pct"], 18.0)
        self.assertEqual(q["net_margin"], 8.1)
        self.assertEqual(q["revenue_qoq"], 2.7)

    def test_yoy_needs_the_same_quarter_last_year(self):
        self.assertEqual(self.r["rows"][1]["revenue_yoy"], 14.7)
        self.assertEqual(self.r["rows"][4]["revenue_yoy"], None)

    def test_trailing_twelve_months(self):
        self.assertEqual(self.r["ttm"]["revenue"], 994100.0 * facts.CRORE)
        self.assertEqual(self.r["ttm"]["net_income"], 76200.0 * facts.CRORE)
        self.assertEqual(self.r["ttm"]["eps"], 56.3)

    def test_what_changed_in_words(self):
        lines = facts.changes(self.r)
        self.assertIn("revenue \u20b9254000.00 cr (+16.5% vs a year earlier)", lines[0])
        self.assertIn("EPS \u20b915.10 (+16.2%)", lines[0])
        self.assertTrue(any("Operating margin (OPM) 18.0%" in l for l in lines))
        self.assertTrue(any("Net margin 8.1%" in l for l in lines))


class ScreenerFallback(unittest.TestCase):
    def test_infosys_comes_from_screener(self):
        with open(os.path.join(DIR, "screener-INFY.html"), encoding="utf-8") as fh:
            rows = facts.parse_screener(fh.read())
        self.assertEqual(len(rows), 6)
        q = rows[0]
        self.assertEqual(q["end"].isoformat(), "2026-09-30")
        self.assertEqual(q["revenue"], 40200.0 * facts.CRORE)
        self.assertEqual(q["operating_profit"], 10200.0 * facts.CRORE)
        self.assertEqual(q["net_income"], 6800.0 * facts.CRORE)
        self.assertEqual(q["eps"], 16.5)
        self.assertEqual(q["opm_pct"], 25.0)
        self.assertEqual(q["source"], "Screener.in")

    def test_fetch_quarters_falls_back(self):
        rows, source = facts.fetch_quarters("INFY", offline=DIR)
        self.assertEqual(source, "Screener.in")
        rows, source = facts.fetch_quarters("RELIANCE", offline=DIR)
        self.assertEqual(source, "NSE quarterly results")

    def test_a_page_with_no_table_is_refused(self):
        with self.assertRaises(facts.IndiaError):
            facts.parse_screener("<html><body>nothing here</body></html>")


class Cli(unittest.TestCase):
    def test_render_and_metrics_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trader", "metrics.json")
            code, out, err = run(["RELIANCE", "INFY", "--offline", DIR, "--metrics", path])
            self.assertEqual(code, 0, err)
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        self.assertEqual(data["unit"], "INR")
        rows = {r["ticker"]: r for r in data["companies"]}
        self.assertEqual(sorted(rows), ["INFY", "RELIANCE"])
        self.assertEqual(rows["RELIANCE"]["name"], "Reliance Industries Limited")
        self.assertEqual(rows["RELIANCE"]["eps_ttm"], 56.3)
        self.assertEqual(rows["RELIANCE"]["revenue_growth_yoy"], 16.5)
        self.assertEqual(rows["RELIANCE"]["source"], "NSE quarterly results")
        self.assertEqual(rows["INFY"]["source"], "Screener.in")
        self.assertEqual(rows["INFY"]["operating_margin"], 25.0)
        self.assertIn("wrote", out)
        self.assertIn("Reliance Industries Limited (RELIANCE). INR crore except EPS",
                      out.replace("\n", " "))

    def test_unknown_symbol_fails_cleanly(self):
        code, out, err = run(["ZZZZ", "--offline", DIR])
        self.assertEqual(code, 2)
        self.assertIn("no quarterly results for ZZZZ", err)

    def test_json_output(self):
        code, out, err = run(["TCS", "--offline", DIR, "--json", "--quarters", "4"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(len(data[0]["rows"]), 4)
        self.assertEqual(data[0]["ttm"]["eps"], 132.1)
        self.assertEqual(data[0]["name"], "Tata Consultancy Services Limited")


if __name__ == "__main__":
    unittest.main()
