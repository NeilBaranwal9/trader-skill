---
name: trader-orchestrator
description: >-
  The Multi-Day Live Self-Testing and Auto-Calibration Engine. Runs live
  on real NSE market data (09:15 to 15:30 IST) watching your watchlist,
  triggers the SMC Playbook Engine (trader-smc) to detect the five entry
  models M1-M5, runs the reverse-engineered Kronos-2K forecaster
  (trader-kronos) on each setup, logs virtual shadow trades into a
  persistent ledger, then grades every open trade against real market
  High/Low ticks on each subsequent candle close (MFE, MAE, TP1/TP2/SL
  hit, stop-hunt validation, Kronos trajectory error). Continuously
  updates calibration_weights.json so the system learns which Playbook
  entry models and Kronos confidence thresholds perform best on each NSE
  stock or index. Use when the user says "run the self-test", "how did
  the self-tester perform", "show me the shadow trade results",
  "calibrate the models", "back-test the playbook", "what is the win
  rate", or wants the system to grade its own intelligence on live data.
argument-hint: "[run|loop|summary|reset] [symbols]"
---

# trader-orchestrator

The Live Self-Testing Engine closes the feedback loop: it runs the
Playbook engine and the Kronos forecaster against live NSE market data,
logs every setup as a virtual shadow trade, grades the outcome against
what the market actually printed, and learns which models work best on
which symbols.

`${SKILL_DIR}` below is this skill's folder.

```bash
python "${SKILL_DIR}/live_self_tester.py" run RELIANCE TCS HDFCBANK
python "${SKILL_DIR}/live_self_tester.py" loop RELIANCE TCS HDFCBANK --interval 300
python "${SKILL_DIR}/live_self_tester.py" summary
python "${SKILL_DIR}/live_self_tester.py" reset
```

## How it works

1. **Fetch**: Pulls the latest 5-minute candles from Yahoo Finance for
   each symbol in the watchlist (with the `.NS` suffix via
   `trader_india_utils.py`).

2. **Detect**: Runs `smc_engine.analyze()` on the candles. If any of
   the five entry models (M1-M5) trigger, it captures the setup.

3. **Forecast**: Runs `kronos_extended.KronosExtendedPredictor` with 30
   Monte Carlo trajectories to compute win_prob_tp1, win_prob_tp2,
   stop_hunt_prob and displacement_prob against the entry's TP1, TP2 and
   SL levels.

4. **Log**: Writes the shadow trade to
   `state/self_test_ledger.json` with the full Playbook rule trace
   (trend, 3 B's, killzone, entry model, Kronos probabilities) and the
   statutory friction estimate (STT, exchange charges, stamp duty, GST).

5. **Grade**: On every subsequent cycle, checks all open shadow trades
   against the latest candles. Records MFE (Maximum Favorable
   Excursion), MAE (Maximum Adverse Excursion), and whether TP1, TP2 or
   SL was hit first. Validates whether Kronos's stop_hunt_prob was
   correct (did price sweep the OB before displacing).

6. **Calibrate**: Updates `state/calibration_weights.json` with per-model
   and per-symbol win rates, total PnL, and average R:R, so the system
   learns which setups have the highest real-world expectancy.

## The ledger schema

Each shadow trade in `self_test_ledger.json`:

| field | what |
| --- | --- |
| id | symbol + model + timestamp |
| symbol, model, direction | the setup |
| entry_time, entry_price | when and where |
| sl, tp1, tp2 | the structural levels from the dealing range |
| status | open, tp1_hit, tp2_hit, sl_hit |
| mfe, mae | Maximum Favorable/Adverse Excursion in INR |
| friction_inr | estimated STT + exchange + stamp + GST |
| pnl | net result after friction |
| kronos_probabilities | win_prob_tp1, win_prob_tp2, stop_hunt_prob |
| trend, three_bs, killzone | the Playbook rule trace at entry |

## What it reads and writes

| file | what |
| --- | --- |
| Live Yahoo Finance `.NS` data | 5m candles for each symbol |
| `trader-smc/smc_engine.py` | the 11-chapter Playbook detection |
| `trader-kronos/kronos_extended.py` | the Kronos-2K Monte Carlo forecaster |
| `state/self_test_ledger.json` | the shadow trade ledger |
| `state/calibration_weights.json` | the learned model/symbol calibration |

## Safety

- Education and tooling, not financial advice. Shadow trades are
  virtual; no real order is ever placed.
- This skill never calls a broker. It logs, grades and calibrates only.
- Kronos is skipped gracefully if PyTorch is unavailable; the SMC
  engine alone still detects and logs setups.
- No options, intraday leverage, derivatives, short selling or margin.
