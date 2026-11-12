---
name: trader-pelosi
description: Track public Indian promoter and insider disclosures from NSE PIT and SAST feeds, filter transaction modes, and show newly observed filings. Use for promoter buying/selling or disclosure monitoring; it does not track politicians.
metadata:
  argument-hint: "[NSE symbol]"
---

# Trader insider disclosures

Run this folder's `ptr.py` with Python. Resolve `<skill-dir>` to this folder; keep the working directory at the trading project. The historical folder name is retained for compatibility.

```bash
python "<skill-dir>/ptr.py" index --symbol RELIANCE
python "<skill-dir>/ptr.py" new --person-category Promoters --json
python "<skill-dir>/ptr.py" index --all-modes
python "<skill-dir>/ptr.py" sast --from 2026-10-01 --to 2026-10-31
```

## What it reads

NSE's `corporates-pit` feed carries SEBI PIT Regulation 7(2) disclosures; `corporate-sast-reg29` carries substantial acquisition/disposal disclosures. These are different reporting regimes. SAST is not limited to promoters. For legal thresholds, covered persons and deadlines, consult the applicable current SEBI text. PIT reporting involves notice to the company followed by company notice to the exchange; do not equate an exchange filing date with the trade time or guarantee a fixed market-data delay.

Report the person, category, symbol, disclosed date, quantity, value, mode and source. Identify whether the source date is a transaction or filing date before claiming recency. A disclosure is not a complete portfolio or evidence of the trader's motive.

## Filtering and state

Default filtering keeps market modes. `--all-modes` also includes ESOPs, gifts, off-market transfers and pledges. A generic gift or pledge does not imply a sale; do not infer direction without an acquisition/disposal field. Both PIT and SAST windows are applied locally as well as requested from the source. Invalid, duplicate or future records must not become new trade alerts.

`new` reads/writes `trader/state/pelosi.json` and initially shows only the last 45 days. `--dry-run` does not update state. `--today` and `--offline` support reproducible inspection; they do not make fixture data live. `--tickers` or portfolio holdings flag relevant symbols.

Summarize material new disclosures and link the source filing. Any investment decision needs the user's own analysis and risk checks; this reader does not authorize or place orders.

These calculations and disclosures are not financial advice. Actual execution remains subject to trader-risk and the user's explicit yes for the concrete order in trader-broker.
