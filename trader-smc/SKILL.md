---
name: trader-smc
description: >-
  The Deterministic Playbook Engine. Implements the complete 11-Chapter
  Trading Master Playbook (Guardeer SMC/ICT course) as deterministic code
  on multi-timeframe OHLCV data: structure mapping with the Five Hard
  Rules (body-close BOS/CHoCH, left-swing CHoCH/IDM, one-CHoCH-per-flip),
  inside-bar compression and invalid-pullback filtering, FVG (BISI/SIBI)
  with displacement filters, all 5 institutional block types (Standard/
  Extreme OB, Breaker, Mitigation, Rejection, Reclaimed) with 50 percent
  Mean Thresholds, external and internal liquidity (PDH/PDL/PWH/PWL, EQH/
  EQL, BSL/SSL), ITH/ITL/STH/STL three-candle grammar as first-line
  defence, dealing range premium/discount/equilibrium, OTE 0.618-0.786,
  Indian opening-range CBDR sigma projections, IST killzones (09:15-09:45
  Judas, 09:45-11:30 Morning Displacement, 11:30-13:15 Midday Trap,
  13:15-14:45 Afternoon Displacement), the 3 B's checklist and the five
  ranked entry models M1-M5 on NSE/BSE equities and indices. Use when the
  user says "analyze the structure", "where is the order block", "is there
  an FVG", "what is the dealing range", "check the killzones", "what
  model is setting up", "show me the BOS/CHoCH", or wants any SMC/ICT
  concept evaluated on a live chart.
argument-hint: "[symbol] [--timeframe 5m]"
---

# trader-smc

The Deterministic Playbook Engine reads multi-timeframe OHLCV data and
produces a complete `SMCChartState`: every structure event, every block,
every liquidity pool, the dealing-range position, the killzone clock, the
3 B's checklist and any active entry models, exactly as the 11-Chapter
Trading Master Playbook defines them.

The canonical rule specification lives in `playbook_rules_spec.json` (167
rules, every one carrying its chapter citation) and the human-readable
manual in `PLAYBOOK_REFERENCE.md`, both in this folder. The engine
implements those rules with zero approximation.

`${SKILL_DIR}` below is this skill's folder.

```bash
python "${SKILL_DIR}/smc_engine.py" analyze RELIANCE --timeframe 5m
python "${SKILL_DIR}/smc_engine.py" analyze RELIANCE --htf 1h --ltf 5m
python "${SKILL_DIR}/smc_engine.py" state BANKNIFTY --json
```

## What it reads and writes

| file | what |
| --- | --- |
| Live OHLCV (Yahoo Finance `.NS` / NSE) or offline fixtures | candle data for any timeframe from 1m to 1D |
| `playbook_rules_spec.json` | the 167-rule canonical specification (every rule with its citation) |
| `PLAYBOOK_REFERENCE.md` | the full manual, chapter by chapter |
| `PLAYBOOK_VERIFICATION.md` | the compilation log (every file read, every rule counted) |

## The Five Hard Rules (never violate)

1. BOS/CHoCH require a **body close** beyond the level; a wick-only breach
   is a liquidity sweep, not a break (CH03.R02).
2. IDM does **not** require a body close; a wick/tap is enough (CH03.R03).
3. CHoCH is always a **left swing**; a right-side swing is never a CHoCH
   (CH03.R04).
4. A higher high/lower low is confirmed by the IDM on its **left** side,
   the first nearest left swing (CH03.R05).
5. **One CHoCH per trend change**; subsequent breaks are BOS (CH03.R06).

## What the engine outputs

- **Structure**: active and swept IDM levels, confirmed major swing
  highs/lows, BOS/CHoCH events (body-close only, wick-sweep flagged
  separately), ITH/ITL/STH/STL pivots with the three-candle grammar.
- **Blocks**: all 5 types with proximal, distal and 50 percent Mean
  Threshold prices; mitigation status; breaker two-sided-liquidity
  verification.
- **FVGs**: unmitigated zones with 50 percent Consequent Encroachment.
- **Liquidity**: PDH/PDL/PWH/PWL, EQH/EQL, BSL/SSL (external), internal
  liquidity pools, swept status.
- **Dealing Range**: equilibrium, premium/discount percent, OTE
  0.618/0.705/0.786 levels.
- **Killzones**: which IST window is active (Judas 09:15-09:45, Morning
  Displacement 09:45-11:30, Midday Trap 11:30-13:15, Afternoon
  Displacement 13:15-14:45); Indian opening-range CBDR sigma projections.
- **3 B's**: liquidity taken? imbalance rebalanced? MSS done?
- **Entry Models**: any M1-M5 that is currently setting up, with exact
  entry, distal hard SL, trailing ITH/ITL SL, TP1 (internal liquidity),
  TP2 (external liquidity).

## The Five Ranked Entry Models (Chapter 6)

| Model | Trigger | Probability |
| --- | --- | --- |
| M1 IDM Sweep | IFSC candle body-closes beyond the IDM | 50 percent with unmitigated zones; 95-100 percent clean |
| M2 First OB | Body close past IDM the wrong way; next candle taps the first OB with wick rejection | 80 percent minimum |
| M3 HTF POI + LTF MSS | HTF POI rejection, then LTF MSS + FVG tap | High |
| M4 Extreme OB | First OB broken (trap); use the extreme OB nearest CHoCH | Use only at the extreme |
| M5 CHoCH Sweep | Extreme OB disrespected; CHoCH swept with body close | 90 percent |

## How to use

1. Fetch candles for the symbol and timeframe (or pass offline data).
2. Run the engine; it outputs the full `SMCChartState` as JSON or a
   readable report.
3. Cite the exact chapter rule that governs anything the user asks about.
4. Never place an order from this skill alone; it feeds `/trader-brain`
   which combines it with Kronos forecasts, institutional flow and the
   self-test track record before producing a recommendation.

## Safety

- Education and tooling, not financial advice. Nothing in this pack is a
  recommendation to buy or sell anything.
- This skill never places an order. It reads price and produces structure
  state. Any trade goes through `/trader-brain`, then `/trader-risk`, then
  `/trader-broker` with the user's explicit yes.
- No options, intraday leverage, derivatives, short selling or margin
  unless the config allows it and the user confirms.
