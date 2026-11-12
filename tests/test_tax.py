import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

lots = load("trader-tax", "lots")

PF_PATH = os.path.join(FIX, "trader-tax", "portfolio.json")
PRICES_PATH = os.path.join(FIX, "trader-tax", "prices.json")
TODAY = datetime.date(2026, 10, 21)
D = datetime.date
EPS = 0.01


def pf():
    with open(PF_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def prices():
    with open(PRICES_PATH, encoding="utf-8") as fh:
        return json.load(fh)["prices"]


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = lots.main(argv)
    return code, out.getvalue(), err.getvalue()


class IndianTerms(unittest.TestCase):
    def test_holding_period_boundaries(self):
        self.assertEqual(lots.term(D(2026, 10, 21), D(2026, 10, 21)), "intraday")
        self.assertEqual(lots.term(D(2025, 10, 21), D(2026, 10, 21)), "short")
        self.assertEqual(lots.term(D(2025, 10, 22), D(2026, 10, 21)), "short")
        self.assertEqual(lots.term(D(2025, 10, 20), D(2026, 10, 21)), "long")

    def test_leap_day(self):
        self.assertEqual(lots.term(D(2024, 2, 29), D(2025, 2, 28)), "short")
        self.assertEqual(lots.term(D(2024, 2, 29), D(2025, 3, 1)), "long")

    def test_rates_and_exemption(self):
        est = lots.estimate_tax(50000, 0)
        self.assertEqual(est["stcg_tax"], 10000.0)
        est = lots.estimate_tax(0, 200000)
        self.assertEqual(est["ltcg_tax"], (200000 - 125000) * 0.125)
        self.assertEqual(lots.estimate_tax(0, 100000)["ltcg_tax"], 0.0)
        self.assertEqual(lots.estimate_tax(-5000, 0)["total_tax"], 0.0)

    def test_fiscal_year_helpers(self):
        self.assertEqual(lots.fy_of(D(2026, 10, 21)), (2026, 2027))
        self.assertEqual(lots.fy_of(D(2026, 3, 31)), (2025, 2026))
        start, end = lots.fy_bounds((2026, 2027))
        self.assertEqual((start.isoformat(), end.isoformat()),
                         ("2026-04-01", "2027-03-31"))

    def test_round_trip_friction_matches_the_rates(self):
        value = 108000.0
        want = (value * (0.001 + 0.0000297) * 2 + value * 0.00015
                + 0.18 * 2 * value * 0.0000297)
        self.assertAlmostEqual(lots.round_trip_friction(value), round(want, 2), places=2)

    def test_fifo_is_the_only_lot_order(self):
        tcs = lots.lots_of(pf())["TCS"]
        sale = lots.simulate_sale(tcs, 22, 4100.0, TODAY)
        self.assertEqual([u["id"] for u in sale["lots"]], ["TCS-1", "TCS-2"])
        self.assertEqual([u["shares"] for u in sale["lots"]], [20, 2])
        self.assertAlmostEqual(sale["gain"], 12000 + 2 * 50, places=2)
        self.assertEqual(sale["long"], 12000.0)
        with self.assertRaises(lots.TaxError):
            lots.simulate_sale(tcs, 30, 4100.0, TODAY)

    def test_there_is_no_wash_sale_machinery(self):
        for name in ("wash_check", "disallowed", "recent_loss_sales", "rebuy_date"):
            self.assertFalse(hasattr(lots, name), name)


class Unrealized(unittest.TestCase):
    def test_by_lot_with_terms(self):
        rows, totals, missing = lots.unrealized(pf(), prices(), TODAY)
        self.assertEqual(missing, [])
        by = {r["id"]: r for r in rows}
        self.assertEqual(by["HDFCBANK-1"]["term"], "short")
        self.assertAlmostEqual(by["HDFCBANK-1"]["gain"], -6000.0, places=2)
        self.assertEqual(by["INFY-1"]["term"], "long")
        self.assertAlmostEqual(by["INFY-1"]["gain"], -4000.0, places=2)
        self.assertEqual(by["RELIANCE-1"]["term"], "intraday")
        self.assertEqual(by["TCS-1"]["term"], "long")
        self.assertEqual(by["TCS-2"]["term"], "short")
        self.assertEqual(by["TCS-1"]["long_term_on"], "2026-06-11")
        self.assertEqual(by["ICICIBANK-1"]["long_term_on"], "2027-01-06")
        hdfc = [t for t in totals if t["ticker"] == "HDFCBANK"][0]
        self.assertAlmostEqual(hdfc["gain"], -6000.0, places=2)

    def test_shares_without_lots_are_refused(self):
        with self.assertRaises(lots.TaxError):
            lots.lots_of({"positions": [{"ticker": "TCS", "shares": 3}]})

    def test_example_portfolio_is_the_reel_buy(self):
        from _load import ROOT
        with open(os.path.join(ROOT, "trader-tax", "portfolio.example.json"),
                  encoding="utf-8") as fh:
            ex = json.load(fh)
        self.assertEqual({t: round(l[0]["cost"]) for t, l in lots.lots_of(ex).items()},
                         {"RELIANCE": 125000, "TCS": 118900, "HDFCBANK": 88200,
                          "ICICIBANK": 68200, "INFY": 49600})
        self.assertEqual(ex["cash"], 50000)


class Harvest(unittest.TestCase):
    def test_finds_the_fifo_reachable_losses(self):
        c = lots.harvest(pf(), prices(), TODAY, min_loss=500)
        self.assertEqual([x["ticker"] for x in c], ["HDFCBANK", "INFY"])
        hdfc, infy = c
        self.assertEqual(hdfc["lots"], ["HDFCBANK-1"])
        self.assertEqual(hdfc["short"], -6000.0)
        self.assertEqual(hdfc["est_tax_saving"], 1200.0)
        self.assertAlmostEqual(hdfc["est_friction"], 239.77, places=2)
        self.assertAlmostEqual(hdfc["est_net_saving"], 960.23, places=2)
        self.assertTrue(hdfc["net_positive"])
        self.assertEqual(hdfc["rebuy_on_or_after"], "2026-10-22")
        self.assertEqual(hdfc["sell_before"], "2027-03-31")
        self.assertEqual(infy["lots"], ["INFY-1"])
        self.assertEqual(infy["long"], -4000.0)
        self.assertEqual(infy["est_tax_saving"], 500.0)
        self.assertTrue(infy["net_positive"])

    def test_a_loss_lot_behind_a_gain_lot_is_not_reachable(self):
        """ICICIBANK-2 is at a loss, but FIFO must eat the ICICIBANK-1 gain
        in front of it, which nets +2,000: not a candidate."""
        cands = lots.harvest(pf(), prices(), TODAY, min_loss=0)
        self.assertNotIn("ICICIBANK", [c["ticker"] for c in cands])

    def test_only_net_positive_candidates_become_orders(self):
        c = lots.harvest(pf(), prices(), TODAY, min_loss=0,
                         realized={"short": 100000, "long": 300000})
        orders = lots.harvest_orders(c)
        self.assertEqual([o["symbol"] for o in orders], ["HDFCBANK", "INFY"])
        for o in orders:
            self.assertEqual(o["side"], "sell")
            self.assertEqual(o["product"], "CNC")
            self.assertEqual(o["qty"], str(int(float(o["qty"]))))
            self.assertIn("no wash-sale rule", o["why"])
            self.assertIn("STT", o["why"])
            self.assertIn("Not tax advice", o["why"])

    def test_a_big_friction_eats_the_saving(self):
        """A 5,000 rupee loss spread over 1.6 crore of shares: the STT,
        exchange fees and stamp duty cost far more than the tax it saves."""
        p = {"cash": 0, "positions": [
            {"ticker": "HDFCBANK", "lots": [{"id": "HDFCBANK-1", "date": "2026-09-01",
                                             "shares": 10000,
                                             "cost": 18005000.0}]}]}
        c = lots.harvest(p, {"HDFCBANK": 1800.0}, TODAY, min_loss=0)
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["est_tax_saving"], 1000.0)
        self.assertGreater(c[0]["est_friction"], 30000)
        self.assertFalse(c[0]["net_positive"])
        self.assertEqual(lots.harvest_orders(c), [])

    def test_thresholds(self):
        self.assertEqual(lots.harvest(pf(), prices(), TODAY, min_loss=5000),
                         [c for c in lots.harvest(pf(), prices(), TODAY, min_loss=500)
                          if c["ticker"] == "HDFCBANK"])
        self.assertEqual(lots.harvest(pf(), prices(), TODAY, min_loss=10000), [])


class RecordSale(unittest.TestCase):
    def test_sell_record_updates_lots_and_logs_the_fy(self):
        p, st = pf(), {"realized": []}
        sale = lots.simulate_sale(lots.lots_of(p)["ICICIBANK"], 40, 1100.0, TODAY)
        self.assertAlmostEqual(sale["gain"], 3000 - 500, places=2)
        p, st = lots.record_sale(p, "ICICIBANK", sale, TODAY, 1100.0, st)
        icici = [x for x in p["positions"] if x["ticker"] == "ICICIBANK"][0]
        self.assertEqual(icici["shares"], 10)
        self.assertEqual([l["id"] for l in icici["lots"]], ["ICICIBANK-2"])
        self.assertEqual(icici["lots"][0]["shares"], 10)
        self.assertAlmostEqual(p["cash"], 50000 + 44000, places=2)
        rec = st["realized"][0]
        self.assertEqual(rec["short"], 2500.0)
        fy = lots.realized_fy(st, (2026, 2027))
        self.assertEqual((fy["short"], fy["count"]), (2500.0, 1))
        self.assertEqual(lots.realized_fy(st, (2025, 2026))["count"], 0)

    def test_an_intraday_lot_is_speculative(self):
        p, st = pf(), {"realized": []}
        sale = lots.simulate_sale(lots.lots_of(p)["RELIANCE"], 20, 2510.0, TODAY)
        self.assertEqual(sale["lots"][0]["term"], "intraday")
        self.assertEqual(sale["intraday"], 20 * 2510.0 - 49000.0)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.pf = os.path.join(self.d, "portfolio.json")
        shutil.copy(PF_PATH, self.pf)
        self.state = os.path.join(self.d, "tax.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def common(self):
        return ["--portfolio", self.pf, "--prices", PRICES_PATH,
                "--state", self.state, "--today", "2026-10-21"]

    def test_report_shows_the_fy_summary(self):
        code, text, _ = run(["report", "--lots"] + self.common())
        self.assertEqual(code, 0)
        self.assertIn("HDFCBANK-1", text)
        self.assertIn("intraday", text)
        self.assertIn("FY 2026-27", text)
        self.assertIn("Not tax advice", text)

    def test_sell_fifo_with_tax_estimate(self):
        code, text, _ = run(["sell", "TCS", "22", "--price", "4100"] + self.common())
        self.assertEqual(code, 0)
        self.assertIn("FIFO, as the Income Tax Department mandates", text)
        self.assertIn("TCS-1", text)
        self.assertIn("TCS-2", text)
        self.assertIn("gain \u20b912,100", text)
        self.assertIn("Estimated tax on this sale at FY 2026-27 rates", text)
        self.assertIn("no wash-sale rule", text)
        code, _, err = run(["sell", "ZZZZ", "2", "--price", "4100"] + self.common())
        self.assertEqual(code, 1)
        self.assertIn("no lots for ZZZZ", err)

    def test_harvest_write_and_then_fy(self):
        out = os.path.join(self.d, "orders.json")
        # Harvesting needs known taxable gains to offset, not just a loss lot.
        with open(self.state, "w", encoding="utf-8") as fh:
            json.dump({"realized": [{"date": "2026-09-01", "short": 100000,
                                     "long": 300000}]}, fh)
        code, text, _ = run(["harvest", "--min-loss", "500", "--write", out]
                            + self.common())
        self.assertEqual(code, 0)
        self.assertIn("no wash-sale rule", text)
        self.assertIn("2026-10-22", text)
        with open(out, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["created_by"], "trader-tax")
        self.assertEqual([o["symbol"] for o in doc["orders"]], ["HDFCBANK", "INFY"])
        code, _, _ = run(["harvest", "--min-loss", "10000"] + self.common())
        self.assertEqual(code, 1)

        run(["sell", "TCS", "10", "--price", "4100", "--record"] + self.common())
        code, text, _ = run(["fy"] + self.common())
        self.assertEqual(code, 0)
        self.assertIn("FY 2026-27 (2026-04-01 to 2027-03-31)", text)
        self.assertIn("Section 111A at 20%", text)
        self.assertIn("Section 112A at 12.5%", text)
        self.assertIn("\u20b91,25,000 exemption", text)
        code, text, _ = run(["fy", "--fy", "2026-27"] + self.common())
        self.assertIn("Estimated tax", text)
        code, _, err = run(["fy", "--fy", "not-a-fy"] + self.common())
        self.assertEqual(code, 1)
        self.assertIn("2026-27", err)

    def test_missing_portfolio(self):
        code, _, err = run(["report", "--portfolio", os.path.join(self.d, "nope.json")])
        self.assertEqual(code, 1)
        self.assertIn("no portfolio", err)


if __name__ == "__main__":
    unittest.main()
