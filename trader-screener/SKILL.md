---
name: trader-screener
description: Filter and rank companies using user-selected financial rules from a metrics JSON or CSV file. Use for screening a watchlist, comparing rule passes/failures, or building a fundamentals shortlist.
metadata:
  argument-hint: "[metrics file] [--rules rules.json]"
---

# Trader screener

Run this folder's `screen.py` with Python. Replace `<skill-dir>` with the absolute directory and keep data paths relative to the trading project.

```bash
python "<skill-dir>/screen.py" trader/metrics.json --rules trader/rules.json --prices trader/prices.json --out trader/shortlist.json
```

## Data and rules

Metrics may be a JSON list, `{"companies": [...]}`, or CSV with a `ticker` column. Financial numbers may contain INR symbols, digit grouping or percentages. Use `facts.py --metrics` from trader-analyst when reported NSE company results are required. Samples are fixtures; they are not current verified company results.

Rules follow `rules.example.json`:

```json
{"rules": [{"metric": "revenue_growth_yoy", "op": ">=", "value": 7}, {"metric": "pe", "op": "<=", "value": 30}], "rank": [{"metric": "pe", "order": "asc", "weight": 1}], "missing": "fail"}
```

Operators: `>`, `>=`, `<`, `<=`, `==`, `!=`, `between` with ordered bounds, and `in`/`not in` with a list. Numeric bounds must be finite. Rank weights must be positive. Ask for missing decision thresholds when phrases such as "cheap" cannot be inferred from the user's context.

With `--prices`, the reader adds P/E for positive trailing EPS and earnings yield. Use quote and financial-period dates when comparing companies. Banking metrics may require different rules from industrial companies.

## Results

Missing/nonfinite metrics fail rules by default. `missing: skip` explicitly ignores those rules and lists the gaps; describe that reduced coverage. Passing companies are ranked by weighted percentiles, using only available rank metrics and showing omitted metrics. Ranking is relative to the current candidate set, not a forecast of returns.

Report each pass/failure with the number and threshold, then the shortlist and its data dates. Exit 1 means nobody passed; exit 2 means invalid input. `--out` writes a shortlist only. Screening does not authorize orders or replace a review of underlying filings.
