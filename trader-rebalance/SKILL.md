---
name: trader-rebalance
description: Compare NSE/BSE equity holdings with target weights and propose whole-share rebalancing trades when drift exceeds a chosen band. Use for portfolio drift, new cash, changed targets, or reducing overweight positions.
metadata:
  argument-hint: "[band in percentage points]"
---

# Trader rebalance

Run Python with the absolute path to this folder's `rebalance.py`; keep the working directory at the trading project. Replace `<skill-dir>` with this directory.

```bash
python "<skill-dir>/rebalance.py" --band 5 --json
python "<skill-dir>/rebalance.py" --band 5 --write
```

## Inputs

`trader/portfolio.json` contains cash and positions (`ticker`, `shares`, optional lots). `trader/prices.json` needs a positive finite price for every holding and target. `trader/targets.json` supplies relative weights. `trader/config.json` supplies the buffer, position cap, minimum/maximum order, blocked symbols and `rebalance_band_pct` (default 5 points). Use actual holdings and report quote timestamps.

## Method

Account value is cash plus all holdings. Targets divide the account less its cash buffer by normalized weights and enforce the position cap. Drift is current account percentage minus target percentage. Only absolute drift greater than the band produces a trade. Whole-share rounding, minimums, cash availability and order caps can prevent reaching the exact target.

Sells precede buys. Buy sizes assume the proposed sells fill; recheck risk and cash after actual fills. Every sell, including `--sell-untracked`, obeys the maximum order. Untracked holdings stay unchanged unless the user asks to sell them. Negative/fractional equity holdings and invalid prices or limits are rejected.

Show the drift table, proposed quantities, capped/skipped trades and estimated cash after all fills. Check FIFO tax consequences with trader-tax before a sale. `--write [PATH]` writes proposals to `trader/orders.json` by default; trader-risk and trader-broker handle current account checks and the user's order approval. Exit 1 means no orders were proposed; read the notes to distinguish small trades from holdings already within the band.

These calculations and disclosures are not financial advice. Actual execution remains subject to trader-risk and the user's explicit yes for the concrete order in trader-broker.
