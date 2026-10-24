---
name: trader-screener
description: >-
  The Stock Screener for India. Checks a list of companies against the
  user's own rules (revenue growth, OPM, EPS, P/E, earnings yield,
  anything in the metrics file), says exactly which rule each company
  passes or fails and by how much, and ranks the ones that pass into a
  shortlist. Reads the metrics /trader-analyst writes from NSE quarterly
  results and Screener.in, or any CSV with a ticker column (rupee
  signs, Indian digit grouping and percent signs tolerated). Use when
  the user says "screen for stocks", "find me companies that", "filter
  my watchlist", "which of these pass my rules", "shortlist candidates",
  "rank these stocks", or "growing companies under 30 times earnings"
  with NSE symbols like RELIANCE, TCS, HDFCBANK, INFY, ICICIBANK.
argument-hint: "[metrics file] [--rules rules.json]"
---

# trader-screener

A screen turns "I want profitable companies that are still growing and
not too expensive" into rules a computer can check, and shows its work:
every pass and every fail comes with the number and the threshold.

Tool in this folder (standard library Python, no network):

```bash
python3 "${CLAUDE_SKILL_DIR}/screen.py" --help
```

## What it reads and writes

- Metrics: `trader/metrics.json` from `/trader-analyst`
  (`facts.py --metrics`; the rows are in INR, revenue in absolute
  rupees, EPS in rupees), or any JSON list or CSV with a `ticker`
  column. CSV numbers may carry the rupee sign, Indian digit grouping
  (9,94,100,000,000) and percent signs.
- Prices (optional): `trader/prices.json`
  (`{"prices": {"RELIANCE": 2500.00}}`, any source; `/trader-alerts`
  writes it). With prices it adds `price`, `pe` (price / trailing EPS,
  only when EPS is positive) and `earnings_yield`.
- Rules: a JSON file, `rules.example.json` in this folder to start from.
- Writes `trader/shortlist.json` with `--out`: who passed, their score
  and why, who failed and why.

## The rules file

```json
{"name": "Growing, profitable, not priced for perfection",
 "rules": [{"metric": "revenue_growth_yoy", "op": ">=", "value": 7},
           {"metric": "operating_margin", "op": ">=", "value": 25},
           {"metric": "pe", "op": "<=", "value": 30}],
 "rank":  [{"metric": "revenue_growth_yoy", "order": "desc", "weight": 2},
           {"metric": "pe", "order": "asc", "weight": 1}],
 "missing": "fail"}
```

Ops: `>`, `>=`, `<`, `<=`, `==`, `!=`, `between` ([low, high]), `in`
and `not in` (a list, for symbols or sectors to leave out).
`"missing": "fail"` fails a company that lacks a metric a rule needs
(banks report differently from manufacturers); `"skip"` ignores that
rule for it and says so. Ranking scores each passing company 0 to 1 per
rank metric and takes the weighted average.

## Steps

1. Turn the user's words into rules. Ask when a threshold is vague
   ("cheap" means what P/E?). Write them to `trader/rules.json`.
2. Get metrics for the candidates: run `/trader-analyst` on them with
   `--metrics trader/metrics.json`, or use the user's own CSV. Prices
   from `trader/prices.json` if P/E matters.
3. Run the screen:

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/screen.py" trader/metrics.json --rules trader/rules.json \
     --prices trader/prices.json --out trader/shortlist.json
   ```

   Exit code 1 means nothing passed: say so and show the closest misses.
4. Report the shortlist with the reasons, the misses with the numbers
   that failed, and the dates the numbers are from (the latest quarter
   end per company, the price date). Suggest `/trader-analyst` on the
   top names before anything else.

## Example (the bundled demo metrics)

Metrics from NSE results for RELIANCE, TCS, INFY, HDFCBANK and
ICICIBANK, prices at the 2026-10-21 close, and `rules.example.json`:

```
Growing, profitable, not priced for perfection: 2 of 5 companies pass.
 1. PASS ICICIBANK  ICICI Bank Limited  score 1.00   (growth 10.6, OPM 43, P/E 16.8)
 2. PASS HDFCBANK   HDFC Bank Limited   score 0.00   (growth 7.6, OPM 42, P/E 19.7)
    FAIL INFY       revenue_growth_yoy 6.9, needs >= 7
    FAIL TCS        pe 31, needs <= 30
    FAIL RELIANCE   operating_margin 18, needs >= 25; pe 44.4, needs <= 30
```

Then the caveats a careful analyst adds: the numbers are as reported on
the NSE tape, unaudited where marked, and a screen is a filter on them,
not a recommendation.

## What it never does

- Never calls a passing company a buy. A screen is a filter on
  reported numbers, not a recommendation.
- Never fills in a missing number or guesses a metric: missing means
  missing.
- Never sends anything to `/trader-budget` or an order path by itself.

## Safety

Education and tooling, not financial advice. This skill only filters
numbers. Nothing places an order except `/trader-broker`, after
`/trader-risk` passes and the user types an explicit yes for that
order.
