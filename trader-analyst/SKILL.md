---
name: trader-analyst
description: Read Indian companies' quarterly financial results, compare revenue, profit, EPS and margins, and produce metrics for screening. Use for earnings analysis or reported financial trends; a ticker mentioned alone does not request this workflow.
metadata:
  argument-hint: "[NSE symbols]"
---

# Trader analyst

Use this folder's `facts.py` with Python. Replace `<skill-dir>` with its absolute directory; keep the working directory at the trading project.

```bash
python "<skill-dir>/facts.py" RELIANCE TCS --quarters 8 --json
python "<skill-dir>/facts.py" RELIANCE TCS --metrics trader/metrics.json
```

## Sources and accounting basis

The reader tries NSE's `results-comparision` endpoint, then the consolidated quarterly table at `https://www.screener.in/company/<SYMBOL>/consolidated/`. Endpoints and fields can change. A missing or unfamiliar table is a data failure, not zero earnings. Report the actual source, period end and audited/unaudited status; verify source units and standalone versus consolidated basis against the filing before relying on a comparison.

The current adapter interprets monetary table values as crore and converts them to INR (1 crore = 10,000,000); EPS remains INR per share. Do not apply that adapter to differently scaled feeds. NSE operating profit is derived from revenue and reported OPM. The fallback can derive OPM from sales and operating profit; it must not divide by zero. Bank income/margins are not automatically comparable to manufacturers.

## Output and interpretation

- Year-on-year growth compares the matching quarter; quarter-on-quarter growth requires the immediately preceding calendar quarter.
- TTM values require four consecutive quarter ends and all four values for the particular metric. Missing EPS leaves EPS blank without suppressing available revenue/profit.
- `--metrics FILE` merges one row per ticker for trader-screener. Report each company's period date; a file update date does not make every company current.
- Missing data stays missing; numerical zero remains zero. Duplicate periods need a consistent filing basis before analysis.

Explain changes in revenue, earnings and margins. Investigate material one-offs in the source filing instead of treating an unusual ratio as proof of its cause. The bundled metrics and offline fixtures are examples, not evidence of actual current results. The output does not establish a buy/sell recommendation.
