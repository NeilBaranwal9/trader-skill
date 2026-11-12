"""Offline regressions for malformed data and misleading portfolio calculations."""
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from _load import FIX, load

size = load("trader-budget", "size")
rebalance = load("trader-rebalance", "rebalance")
tax = load("trader-tax", "lots")
facts = load("trader-analyst", "facts")
screen = load("trader-screener", "screen")
deals = load("trader-copycat", "edgar13f")
pit = load("trader-pelosi", "ptr")
news = load("trader-news", "news")
DAY = dt.date(2026, 10, 21)


class SizingInputs(unittest.TestCase):
    def test_crypto_leftover_uses_fractional_cost(self):
        result = size.whole_shares({"A": 25, "B": 25}, {"A": 5000, "B": 6000},
                                   ["A", "B"], 100, 100, market="crypto")
        self.assertEqual(result, {"A": 0.02, "B": 0})

    def test_budget_respects_maximum_order(self):
        result = size.size(size.parse_weights({"A": 1}),
                           {"budget": 100000, "cash_buffer_pct": 0,
                            "max_position_pct": 100, "max_order_inr": 10000},
                           prices={"A": 100})
        self.assertEqual(result["invested"], 10000)

    def test_invalid_prices_budgets_and_weights(self):
        for invalid in (float("nan"), float("inf"), -1, True):
            with self.subTest(invalid=invalid), self.assertRaises(size.SizeError):
                size.size(size.parse_weights({"A": 1}), {"budget": invalid}, prices={"A": 100})
        for invalid in (0, -1, float("nan"), True):
            with self.subTest(price=invalid), self.assertRaises(size.SizeError):
                size.size(size.parse_weights({"A": 1}), {"budget": 100000}, prices={"A": invalid})
        with self.assertRaises(size.SizeError):
            size.parse_weights({"A": float("nan")})

    def test_suffix_aliases_do_not_evade_duplicate_check(self):
        with self.assertRaises(size.SizeError):
            size.size(size.parse_weights({"TCS": 1, "TCS.NS": 1}),
                      {"budget": 100000}, prices={"TCS": 100})

    def test_untracked_sale_also_obeys_order_cap(self):
        result = rebalance.plan({"cash": 0, "positions": [{"ticker": "OLD", "shares": 5000}]},
                                {"OLD": 100, "NEW": 100}, {"NEW": 100},
                                {"max_order_inr": 10000}, sell_untracked=True)
        sale = next(o for o in result["orders"] if o["side"] == "sell")
        self.assertEqual(sale["qty"], "100")

    def test_large_sell_quantity_has_no_display_commas(self):
        result = rebalance.plan({"cash": 0, "positions": [{"ticker": "OLD", "shares": 2000}]},
                                {"OLD": 10, "NEW": 10}, {"NEW": 100}, {}, sell_untracked=True)
        self.assertEqual(result["orders"][0]["qty"], "2000")

    def test_fractional_holdings_rejected(self):
        with self.assertRaises(rebalance.RebalanceError):
            rebalance.holdings_of({"positions": [{"ticker": "A", "shares": 1.5}]})


class FinancialResults(unittest.TestCase):
    def quarter(self, date, eps=1):
        return {"end": dt.date.fromisoformat(date), "period": date, "revenue": 100,
                "net_income": 10, "eps": eps}

    def test_ttm_requires_four_consecutive_quarters(self):
        rows = [self.quarter(d) for d in ("2026-09-30", "2026-06-30", "2025-12-31", "2025-09-30")]
        result = facts.analyse(rows)
        self.assertEqual(result["ttm"], {})
        self.assertIsNone(result["rows"][1]["revenue_qoq"])

    def test_ttm_report_works_when_eps_unavailable(self):
        rows = [self.quarter(d, None) for d in ("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31")]
        self.assertIn("EPS -", facts.render(facts.analyse(rows)))

    def test_zero_net_profit_stays_zero(self):
        row = facts.nse_result_row({"bsPeriod": "Sep 2026", "revenue": 10, "netProfit": 0})
        self.assertEqual(row["net_income"], 0)

    def test_screener_table_id_ttm_header_and_expand_marker(self):
        html = "<table id='quarters'><tr><th></th><th>Jun 2026</th><th>TTM</th></tr><tr><td>Sales +</td><td>0</td><td>50</td></tr><tr><td>Operating Profit</td><td>1</td><td>4</td></tr></table>"
        rows = facts.parse_screener(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["revenue"], 0)
        self.assertIsNone(rows[0]["opm_pct"])

    def test_unrelated_table_is_not_used_as_quarterly_results(self):
        with self.assertRaises(facts.IndiaError):
            facts.parse_screener("<table><tr><td>Sales</td><td>100</td></tr></table>")

    def test_nonfinite_metric_cannot_pass_not_equal(self):
        rows = screen.screen([{"ticker": "A", "pe": float("nan")}],
                             {"rules": [{"metric": "pe", "op": "!=", "value": 1}]})
        self.assertFalse(rows[0]["passed"])

    def test_incompatible_equality_does_not_evaluate_other_operators(self):
        self.assertFalse(screen.check({"x": 4}, {"metric": "x", "op": "==", "value": "growth"})[0])

    def test_bad_rank_weights_rejected(self):
        for invalid in (0, -1, float("inf"), True):
            with self.subTest(invalid=invalid), self.assertRaises(screen.ScreenError):
                screen.check_rules({"rank": [{"metric": "pe", "weight": invalid}]})

    def test_single_ascending_rank_has_full_score(self):
        rows = screen.screen([{"ticker": "A", "pe": 10}], {"rank": [{"metric": "pe", "order": "asc"}]})
        self.assertEqual(rows[0]["score"], 1)


class TaxAccounting(unittest.TestCase):
    def portfolio(self, cost=2000):
        return {"positions": [{"ticker": "A", "shares": 10,
                               "lots": [{"id": "A-1", "date": "2026-01-01", "shares": 10, "cost": cost}]}]}

    def test_brokerage_itself_is_in_friction(self):
        self.assertAlmostEqual(tax.round_trip_friction(10000, 20) - tax.round_trip_friction(10000), 47.2)

    def test_short_loss_offsets_long_gain(self):
        self.assertEqual(tax.estimate_tax(-25000, 150000)["total_tax"], 0)
        self.assertEqual(tax.estimate_tax(10000, -100000)["total_tax"], 2000)

    def test_numeric_lot_id_sale_reduces_holdings(self):
        pf = self.portfolio(cost=1000)
        pf["cash"] = 0
        pf["positions"][0]["lots"][0]["id"] = 1
        sale = tax.simulate_sale(tax.lots_of(pf)["A"], 5, 100, DAY)
        updated, state = tax.record_sale(pf, "A", sale, DAY, 100, {})
        self.assertEqual(updated["positions"][0]["shares"], 5)
        self.assertEqual(updated["positions"][0]["lots"][0]["cost"], 500)
        self.assertEqual(updated["cash"], 500)
        self.assertEqual(state["realized"][0]["shares"], 5)

    def test_unknown_or_zero_taxable_gains_do_not_generate_orders(self):
        conditional = tax.harvest(self.portfolio(), {"A": 100}, DAY, min_loss=0)
        self.assertEqual(tax.harvest_orders(conditional), [])
        known_zero = tax.harvest(self.portfolio(), {"A": 100}, DAY, min_loss=0, realized={})
        self.assertEqual(known_zero[0]["est_tax_saving"], 0)
        self.assertEqual(tax.harvest_orders(known_zero), [])

    def test_two_harvests_cannot_reuse_the_same_gain(self):
        pf = self.portfolio()
        pf["positions"].append({"ticker": "B", "shares": 10,
                                "lots": [{"id": "B-1", "date": "2026-01-01", "shares": 10, "cost": 2000}]})
        candidates = tax.harvest(pf, {"A": 100, "B": 100}, DAY, min_loss=0, realized={"short": 1000})
        self.assertEqual(len(tax.harvest_orders(candidates)), 1)
        self.assertEqual(sum(c["est_tax_saving"] for c in candidates), 200)

    def test_partial_fifo_lot_stops_at_available_tax_offset(self):
        pf = {"positions": [{"ticker": "A", "shares": 1000,
                              "lots": [{"date": "2026-01-01", "shares": 1000, "cost": 200000}]}]}
        candidates = tax.harvest(pf, {"A": 100}, DAY, min_loss=1000, realized={"short": 1000})
        self.assertEqual(candidates[0]["shares"], 10)
        self.assertAlmostEqual(candidates[0]["est_net_saving"], 197.78)
        self.assertEqual(tax.harvest_orders(candidates)[0]["qty"], "10")

    def test_explicit_zero_sale_price_cannot_fall_back_to_quote(self):
        with tempfile.TemporaryDirectory() as directory:
            portfolio, prices, state = [os.path.join(directory, name + ".json")
                                        for name in ("portfolio", "prices", "state")]
            for path, data in ((portfolio, self.portfolio()), (prices, {"prices": {"A": 100}})):
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(tax.main(["sell", "A", "1", "--price", "0", "--portfolio", portfolio,
                                           "--prices", prices, "--state", state, "--today", DAY.isoformat()]), 1)

    def test_invalid_sale_quantity_and_future_lots_rejected(self):
        lots = tax.lots_of(self.portfolio())["A"]
        for shares in (0, -1, 0.5, float("nan"), True):
            with self.subTest(shares=shares), self.assertRaises(tax.TaxError):
                tax.simulate_sale(lots, shares, 100, DAY)
        with self.assertRaises(tax.TaxError):
            tax.simulate_sale(lots, 1, 100, dt.date(2025, 1, 1))

    def test_duplicate_lot_ids_and_mismatched_holdings_rejected(self):
        pf = self.portfolio()
        pf["positions"][0]["lots"] *= 2
        with self.assertRaises(tax.TaxError):
            tax.lots_of(pf)
        pf = self.portfolio()
        pf["positions"][0]["shares"] = 11
        with self.assertRaises(tax.TaxError):
            tax.lots_of(pf)

    def test_empty_harvest_overwrites_stale_proposals(self):
        with tempfile.TemporaryDirectory() as directory:
            portfolio = os.path.join(directory, "portfolio.json")
            prices = os.path.join(directory, "prices.json")
            orders = os.path.join(directory, "orders.json")
            state = os.path.join(directory, "tax.json")
            for path, data in ((portfolio, self.portfolio()), (prices, {"prices": {"A": 100}}),
                               (orders, {"orders": [{"symbol": "OLD"}]})):
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh)
            with redirect_stdout(io.StringIO()):
                code = tax.main(["harvest", "--portfolio", portfolio, "--prices", prices,
                                 "--state", state, "--today", DAY.isoformat(), "--write", orders])
            self.assertEqual(code, 0)
            with open(orders, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["orders"], [])

    def test_fiscal_year_report_does_not_need_a_portfolio(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()):
            missing = os.path.join(directory, "missing.json")
            self.assertEqual(tax.main(["fy", "--portfolio", missing, "--state", missing,
                                       "--today", DAY.isoformat()]), 0)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(tax.main(["fy", "--fy", "2026-24"]), 1)


class FeedIntegrity(unittest.TestCase):
    def test_find_json_has_no_human_output_appended(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(deals.main(["find", "damani", "--json"]), 0)
        self.assertEqual(len(json.loads(output.getvalue())), 1)

    def test_empty_or_truncated_client_name_cannot_match(self):
        self.assertFalse(deals.client_matches("", ["DAMANI SECURITIES"]))
        self.assertFalse(deals.client_matches("DAM", ["DAMANI SECURITIES"]))

    def test_snapshot_failure_still_reads_history(self):
        with patch.object(deals, "fetch_snapshot", side_effect=deals.IndiaError("unavailable")):
            errors = []
            rows = deals.collect_deals(None, dt.date(2026, 9, 1), DAY, kinds=("bulk",),
                                       offline=os.path.join(FIX, "trader-copycat"), errors=errors)
        self.assertTrue(rows)
        self.assertTrue(errors)

    def test_deals_without_date_or_positive_quantity_are_not_invented(self):
        row = {"symbol": "A", "side": "BUY", "quantity": 1, "value": 100}
        self.assertIsNone(deals.deal_row(row, "bulk"))
        self.assertIsNone(deals.deal_row(dict(row, date="2026-10-21", quantity=0), "bulk"))

    def test_latest_shareholding_period_only(self):
        rows = [{"symbol": "A", "pct": 60, "category": "Promoters", "date": "30-Jun-2026"},
                {"symbol": "A", "pct": 50, "category": "Promoters", "date": "30-Sep-2026"}]
        with patch.object(deals.NSEClient, "get_json", return_value=rows):
            result = deals.fetch_shareholdings("A")
        self.assertEqual(result["buckets"]["promoters"], 50)

    def test_pit_gift_is_not_assumed_sale_and_duplicates_are_removed(self):
        self.assertIsNone(pit.side_of("Gift"))
        row = {"symbol": "A", "date": "21-Oct-2026", "secAcq": 10, "mode": "Market Purchase"}
        self.assertEqual(len(pit.parse_pit([row, row])), 1)

    def test_sast_window_is_applied(self):
        output = io.StringIO()
        with redirect_stdout(output):
            code = pit.main(["sast", "--offline", os.path.join(FIX, "trader-pelosi"),
                             "--from", "2026-01-01", "--to", "2026-01-02", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.getvalue()), [])

    def test_distinct_same_subject_announcements_survive(self):
        rows = news.parse_announcements([{"id": "a", "bd": "21-Oct-2026", "subject": "Financial Result"},
                                         {"id": "b", "bd": "21-Oct-2026", "subject": "Financial Result"}], "A")
        self.assertEqual(len(news.dedupe(news.tag(rows, {"A": None}))), 2)

    def test_full_announcement_time_is_preserved(self):
        row = news.announcement_row({"an_dt": "21-Oct-2026 15:01:02", "subject": "Result"}, "A")
        self.assertEqual(row["time"].isoformat(), "2026-10-21T09:31:02+00:00")
        self.assertEqual(row["time_precision"], "second")

    def test_long_rss_ids_do_not_collide(self):
        prefix = "x" * 130
        xml = "<rss><channel>" + "".join("<item><title>%s</title><guid>%s%s</guid></item>" % (i, prefix, i)
                                                 for i in (1, 2)) + "</channel></rss>"
        rows = news.parse_rss(xml, "A", "fixture")
        self.assertNotEqual(news.fingerprint(rows[0]), news.fingerprint(rows[1]))

    def test_invalid_news_time_returns_error(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(news.main(["--tickers", "A", "--now", "soon"]), 2)


if __name__ == "__main__":
    unittest.main()
