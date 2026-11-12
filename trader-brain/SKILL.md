---
name: trader-brain
description: >-
  Combine SMC chart candidates, optional Kronos forecasts and local paper
  observations into a reasoned buy/sell/wait analysis. Use for a combined
  trading analysis such as "analyze RELIANCE" or "should I buy INFY?".
  Proposals require separate sizing, risk review and order authorization.
metadata:
  argument-hint: "inspect [symbol] [--budget 500000]"
---

# Combined trading analysis

Install alongside `trader-smc`, `trader-kronos` and `trader-orchestrator`.
Run from the user's project; `${SKILL_DIR}` is this folder.

```bash
python "${SKILL_DIR}/brain_cli.py" inspect RELIANCE --budget 500000
python "${SKILL_DIR}/brain_cli.py" inspect BANKNIFTY --no-kronos
python "${SKILL_DIR}/brain_cli.py" inspect BTC-INR --market crypto
python "${SKILL_DIR}/brain_cli.py" selftest --symbol RELIANCE
```

NumPy is required. Kronos additionally needs its optional libraries and
local weights; `--no-kronos` makes an SMC-only analysis. Fetch failures,
missing data and invalid levels must be reported. Insufficient structure
returns AVOID, not an invented trading recommendation.

## What the program actually combines

- SMC candidates on the requested **single timeframe**, dealing range,
  completed-bar structure and the 3 B's heuristic.
- Optional uncalibrated Kronos samples using the same market, interval and
  planned entry/stop/target geometry. Extended context is experimental.
- Related five-minute paper observations for the symbol and active entry
  model, with sample count. These use signal-close entries and do not
  validate the brain's timeframe or OTE proposals. The ledger is
  `trader/state/self_test_ledger.json`, or
  the directory selected by `TRADER_STATE_DIR`.

Institutional/news data is **not fetched or included** in this CLI's
recommendation. Use `trader-copycat`, `trader-pelosi`, `trader-news`, and
`trader-analyst` separately when that evidence is needed. Their installation
alone is not evidence of a current signal.

## Decision and proposal contract

Planned-limit forecasts score entry before exit and report fill frequency
separately from target frequencies conditional on fills. A target entirely
consumed by estimated transaction costs returns AVOID and no order payload.

The logic checks trend, the 3 B's, a current candidate and the correct
premium/discount zone. A supplied equity target frequency below the
heuristic 40% threshold downgrades the result to WAIT. Crypto buys require
available BTC regime evidence and an available Kronos distribution that
passes the configured confluence heuristics; missing evidence cannot pass.
These thresholds have not been empirically calibrated.

For a candidate, the program refines a buy into discount or a sell into
premium at OTE 0.705, validates stop/target direction, and reports indicative
reward/risk after delivery transaction costs. It does not calculate income
tax or automatically invoke portfolio limits. Budget sizing is a maximum
affordable whole-share quantity including an estimated charge allowance,
not a risk-budget allocation. Use `trader-budget` and `trader-risk` before
presenting an executable ticket.

An equity buy with positive affordable quantity may include a proposal
payload. Crypto, index analyses, unknown quantities and sell analyses do not
emit an equity broker payload. A sell needs holdings and instrument review.
A payload is a proposal only: no order has been placed or approved.

Report timeframe and source timestamp, evidence coverage, reasons for the
action or wait, missing forecasts, and the paper sample count. Label all
model frequencies as uncalibrated; do not repeat historical course claims
of 80–100% accuracy. This program never calls a broker.
