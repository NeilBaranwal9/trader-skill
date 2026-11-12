---
name: trader-orchestrator
description: >-
  Record and grade virtual NSE setup trades from completed candles, and
  summarize observed paper outcomes by symbol and model. Use for shadow
  trade runs or their results. It does not place orders, automatically fit
  model thresholds, or provide a historical backtest engine.
metadata:
  argument-hint: "[run|loop|summary|reset] [symbols]"
---

# Shadow trade observations

Install this folder alongside `trader-smc` and `trader-kronos`. NumPy is
required; forecasts additionally need Pandas, PyTorch and local weights.
Missing forecasts are recorded as unavailable and do not become evidence.

```bash
python "${SKILL_DIR}/live_self_tester.py" run RELIANCE TCS --no-kronos
python "${SKILL_DIR}/live_self_tester.py" loop RELIANCE --interval 300 --max-iterations 12
python "${SKILL_DIR}/live_self_tester.py" summary
```

`${SKILL_DIR}` is this folder. Invoke from the user's project so mutable
state stays in `trader/state/`. `TRADER_STATE_DIR` overrides that directory.
Existing ledgers stored inside an installed skill folder are not migrated
or mixed into corrected statistics automatically.

## Simulation contract

1. Fetch completed five-minute candles. Process each symbol independently.
2. Detect a current SMC candidate with the 3 B's and valid entry/stop/target
   ordering. Keep only one active hypothesis per symbol; repeated polling
   does not duplicate the same setup.
3. A new hypothesis starts **pending**, with a one-share limit at the signal
   close. It can fill only on a later completed candle that reaches entry;
   it expires after 24 distinct unfilled bars.
4. Once filled, exit the whole simulated position at TP1 or the hard stop.
   TP2 is a reference level, not a separately measured exit strategy.
   Same-bar stop/target collisions use the stop first. A gap through a stop
   uses the worse opening price. A wick-only entry does not claim a target
   that might have occurred before the fill.
5. Grade each bar once. Completed trades cannot be rewritten by later bars.
   Record fill/exit times, excursions and indicative delivery-charge P&L.
6. Summarize only corrected `simulation_version: 2` observations. Legacy
   records remain preserved but are excluded from current performance.

Writes use atomic file replacement. A ledger lock rejects concurrent writers
rather than losing updates. If a process crashed and left a lock file, inspect
whether a writer still runs before removing that lock.

## Limits and reporting

These are descriptive paper observations. `calibration_weights.json` stores
counts, win rates and P&L; it does **not** learn a new model, fit thresholds,
or establish future expectancy. A win means positive net simulated P&L.
The one-share transaction-cost estimate excludes broker-specific charges,
slippage, partial fills and market impact. Delayed Yahoo bars cannot verify
actual order execution. OHLC cannot resolve within-bar path ambiguity.

Report sample count, timeframe, simulation version, cost assumptions and
open/pending/expired positions separately. Do not present old included-in-
source ledgers as an independently verified track record. Historical
walk-forward evaluation and forecast-error calibration remain separate work.

`reset` clears the selected ledger and calibration; use it only for an
explicit reset request. This skill never calls a broker.
