---
name: trader-smc
description: >-
  Analyze closed OHLCV candles for SMC/ICT structure, BOS/CHoCH, FVGs,
  order-block candidates, liquidity, dealing ranges and session timing.
  Use for chart-structure or setup questions. Produces experimental rule
  candidates, not calibrated win probabilities or executable orders.
metadata:
  argument-hint: "[symbol] [--interval 5m] [--json]"
---

# SMC chart analysis

Run the bundled engine for one symbol and one timeframe. `${SKILL_DIR}`
means this folder; invoke its file by absolute path from the user's project.

```bash
python "${SKILL_DIR}/smc_engine.py" RELIANCE --interval 5m
python "${SKILL_DIR}/smc_engine.py" BANKNIFTY --interval 15m --json
```

Python and NumPy are required. Yahoo Finance supplies candles and may be
unavailable or delayed. The Python API `analyze(candles, market="equity")`
also accepts offline OHLC dictionaries. Supply actual datetime timestamps,
strict chronological order, and `is_closed` or `close_time` metadata when
available. Untimed offline arrays are assumed complete. At least ten
completed bars are required; incomplete data must not be replaced with a
still-forming candle.

## Interpretation

- Body closes through known levels create BOS/CHoCH; wick-only breaches are
  sweeps. Radius-three pivots become available only after their three
  confirming bars. Earlier events remain unchanged when bars are appended.
- The engine preserves original bars for causal event mapping. Its
  inside-bar merge helper is separate and is not used to rewrite history.
- FVGs are three-candle gaps. Order-block candidates have correctly oriented
  proximal/distal edges and are retired after prior mitigation/invalidation.
- PDH/PDL are aggregated from the previous dated session, not the previous
  intraday candle. They are omitted without a previous dated session.
- OTE buy levels lie in discount; `ote_sell` levels lie in premium. Opening
  range calculations use only the latest session. Time windows use IST.
- Entry candidates cover M1, M2, M4 and M5. M2/M4 require a current retest and
  swept IDM. Crypto adds displacement after a block tap on the supplied
  timeframe. `probability: null` means no empirically calibrated estimate.

The engine is a **single-timeframe, partial implementation** of the course.
M3 higher/lower-timeframe confirmation, reclaimed blocks, weekly liquidity,
and complete discretionary rule coverage are not implemented. A reference
citation describes intended concepts; it does not certify implementation or
predictive accuracy. Block classifications and the 3 B's are heuristics.

Read [PLAYBOOK_REFERENCE.md](PLAYBOOK_REFERENCE.md) only for the requested
course concept, and [playbook_rules_spec.json](playbook_rules_spec.json) for
its source rule. The compilation record in
[PLAYBOOK_VERIFICATION.md](PLAYBOOK_VERIFICATION.md) is not a profitability
validation. The Pine file is a separate research overlay, not Python/model
parity.

Report the data timestamp, timeframe, known/unknown evidence, and why a
candidate is active or waiting. Use `trader-brain` for combined analysis and
`trader-risk`/`trader-broker` for any separately authorized order workflow.
This skill itself makes no broker call.
