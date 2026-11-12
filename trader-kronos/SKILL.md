---
name: trader-kronos
description: >-
  Produce Kronos Monte Carlo candle forecasts and target-before-stop sample
  frequencies from completed price history. Use when the user requests a
  Kronos forecast, price distribution, or target/stop simulation. Extended
  contexts are experimental and results are not calibrated trading odds.
metadata:
  argument-hint: "[symbol] [--pred-len 24] [--samples 30]"
---

# Kronos research forecasts

`${SKILL_DIR}` means this folder. Run the bundled Python entrypoint:

```bash
python "${SKILL_DIR}/kronos_extended.py" RELIANCE --pred-len 24 --samples 30 --json
python "${SKILL_DIR}/kronos_extended.py" BANKNIFTY --max-context 2048 --json
```

The default context is **512 bars**, the model's published training context.
`--max-context 2048` opts into experimental rotary-frequency scaling and
windowed tokenization. Supporting a longer tensor does not demonstrate
better accuracy. No attention-temperature compensation is applied.

## Dependencies and data

Install NumPy, Pandas, PyTorch and the dependencies in the vendored Kronos
requirements. Local model/tokenizer weights must be available under
`~/.cache/kronos/` for `NeoQuasar/Kronos-base` and
`NeoQuasar/Kronos-Tokenizer-base`. The library accepts an explicit cache
folder. It resolves the cache's main revision or a single snapshot and
reports missing/ambiguous weights; it does not invent forecasts or silently
download weights. Do not assume a particular machine already has them.

The CLI fetches completed Yahoo 5-minute bars. For Python usage, pass a
DataFrame with open/high/low/close, optional volume/amount, and actual
timestamps in a column or DatetimeIndex. History must be chronological and
finite, with consistent OHLC bounds. Synthetic continuous timestamps across
nights/weekends are invalid. For crypto, pass `market="crypto"`; its future
clock runs continuously. NSE future bar openings are in IST, anchored to
09:15 and strictly before 15:30 on the bundled 2026 calendar. Verify exchange
calendar changes before use in a new year or special session.

## Output contract

`forecast(...)` returns `trajectories` and `mean_trajectory` in the **input
price units**, plus separate `normalized_trajectories`, normalization stats,
and future timestamps. Inputs are limited to the requested context, share
one normalization, and exact overlap trimming prevents duplicate tokens in
an irregular final window. Sampling timestamps follow the rolling token
window. Generated inconsistent OHLC causes an error rather than a reported
probability.

`forecast_cached(...)` keys on closed input content, model, market, interval
and sampling settings. Its p10/p50/p90 are terminal price quantiles;
`prob_up` compares the terminal samples with the last observed close.

`forecast_with_levels(...)` requires ordered entry/stop/target prices and
uses `entry_mode="limit"` by default. Each sample waits for the planned
limit entry before scoring target or stop events. Samples that never reach
entry cannot count as wins. It reports `fill_probability`, `filled_samples`,
conditional `win_prob_tp1`/`win_prob_tp2`, and separate unconditional win
frequencies. When no sample fills, conditional rates are reported as zero
with `filled_samples: 0`; there is no evidence for confluence.

For an existing filled position, pass `entry_mode="filled"` explicitly.
The lower-level `compute_trading_probabilities(...)` retains filled mode as
its default for compatibility. On a wick-only entry bar, a favorable extreme
may have occurred before entry and is not credited. A wick through a hard
stop counts as stopped out; stop/target collisions score stop first and
expose `ambiguous_bar_fraction`. A recovering close does not cancel a stop
loss. Displacement is a simple 0.5% directional close threshold, not a
confirmed structural BOS/MSS.

Always state sample count, horizon, data timestamp, input price units and
experimental context status. Monte Carlo frequencies are uncalibrated model
samples, not observed market win rates. Compare any context/parameter change
with chronological held-out data and transaction costs before claiming an
improvement. This skill makes no broker call.
