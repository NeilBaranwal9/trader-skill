---
name: trader-kronos
description: >-
  The Reverse-Engineered Kronos-2K Forecaster. Patches the open-source
  Kronos-base model (NeoQuasar, 102.3M parameters, 12-layer transformer
  with RoPE, d_model 832, 16 heads, BSQ hierarchical tokenizer with 10-bit
  coarse and 10-bit fine tokens) to extend its context window from 512 to
  2048+ historical K-lines using dynamic NTK-aware rotary base scaling
  (theta prime equals theta times alpha to the d over d minus 2) and
  attention temperature compensation. Implements overlapped rolling-window
  tokenization (window 512, stride 256) for arbitrary-length NSE/BSE
  candle data, Monte Carlo trajectory sampling (30 to 50 paths, temperature
  0.85, top-p 0.90) from the dual s1/s2 heads, trading probability
  computation (win probability TP1, TP2, stop-hunt probability, displacement
  probability) against specific entry and stop levels, and NSE IST
  market-hours timestamp generation (09:15 to 15:30, skipping weekends and
  all 16 NSE holidays). Use when the user says "what does Kronos predict",
  "forecast RELIANCE", "Monte Carlo the next 24 candles", "Kronos says",
  "probability of hitting TP", "will the stop get hunted", or wants a
  2048-context forecast for any NSE stock or index.
argument-hint: "[symbol] [--pred-len 24] [--samples 30]"
---

# trader-kronos

The Reverse-Engineered Kronos-2K Forecaster extends the open-source
Kronos-base model beyond its 512-token training window to 2048+ NSE
candles, extracts Monte Carlo trajectories from its dual (s1, s2) heads,
and computes trading probabilities against specific price levels.

The reverse engineering found that the 512 limit is purely in the
inference pipeline (a fixed-size rolling buffer), NOT in the transformer
architecture: the RoPE embeddings and attention layers handle any sequence
length dynamically. The patches below scale the frequencies and tokenize
longer inputs cleanly without touching any pretrained weight.

`${SKILL_DIR}` below is this skill's folder.

```bash
python "${SKILL_DIR}/kronos_extended.py" RELIANCE
python "${SKILL_DIR}/kronos_extended.py" RELIANCE --pred-len 24 --samples 30 --json
python "${SKILL_DIR}/kronos_extended.py" BANKNIFTY --pred-len 12 --samples 50
```

## The Four Patches

### Patch 1: NTK-Aware RoPE Scaling

The Kronos transformer uses rotary positional embeddings
(`RotaryPositionalEmbedding` in `model/module.py`) with base theta=10000.
The `inv_freq` vector is:

```
inv_freq = 1 / (10000 ^ (arange(0, dim, 2) / dim))
```

For 2048-token contexts, we apply NTK-aware scaling:

```
alpha = 2048 / 512 = 4.0
theta' = 10000 * alpha^(d/(d-2))
m = 0.1 * ln(alpha) + 1.0
```

The scaled base spreads the effective frequency range so positions
beyond 512 are interpolated rather than naively extrapolated. The
attention temperature `m` counteracts the entropy increase from the
longer context. This changes ONLY the frequency computation, never any
pretrained weight.

### Patch 2: Overlapped Rolling-Window Tokenization

The Kronos-Tokenizer-base encodes 512-step windows of
`[open, high, low, close, volume, amount]` into hierarchical (s1, s2)
binary spherical tokens via z-score normalization and 4-layer encoder
self-attention before 10-bit BSQ quantization.

For 2048 candles: encode with `window=512, stride=256` (50 percent
overlap). Each local regime is normalized independently. The token
streams are stitched by discarding the first 256 tokens of each
subsequent window. Decoding uses the terminal (most recent) window's
inverse normalization statistics.

### Patch 3: Dual-Head Monte Carlo Trajectories

Kronos has two prediction heads: the coarse `s1` head (10-bit, vocab
1024) predicts the regime, then the `DependencyAwareLayer` cross-attends
from the fine `s2` head (10-bit, vocab 1024) conditioned on the sampled
s1 embedding. The Monte Carlo extractor:

1. Generates `M=30` to `50` independent autoregressive trajectories
   (temperature 0.85, top-p 0.90).
2. Denormalizes each with the terminal window's stats.
3. Computes `win_prob_tp1`, `win_prob_tp2`, `stop_hunt_prob`
   (a wick breaches the OB distal edge but the body closes back inside),
   `displacement_prob` (a body-close MSS/BOS in the window), and
   `sl_prob` against the user's specific entry, TP1, TP2 and SL levels.

### Patch 4: NSE IST Timestamp Generator

Future bar timestamps are generated strictly inside NSE market hours
(09:15 to 15:30 IST), stepping through valid trading days only. Weekends
and all 16 NSE trading holidays are skipped. The timestamps feed the
Kronos `TemporalEmbedding` (minute, hour, weekday, day, month features)
so the model knows when each future bar occurs.

## What it needs

- PyTorch (installed on this machine: 2.11.0+cpu)
- Model weights from HuggingFace Hub (already downloaded to
  `~/.cache/kronos/`): `NeoQuasar/Kronos-base` and
  `NeoQuasar/Kronos-Tokenizer-base`
- Candle data from Yahoo Finance (`.NS` suffix) or any source that
  provides open/high/low/close/volume

## Architecture (verified from source)

| Component | Value |
| --- | --- |
| Kronos-base layers | 12 |
| d_model | 832 |
| d_ff | 2048 |
| n_heads | 16 |
| s1_bits (coarse) | 10 (vocab 1024) |
| s2_bits (fine) | 10 (vocab 1024) |
| Tokenizer d_model | 256 |
| Tokenizer enc/dec layers | 4 / 4 |
| Training context | 512 |
| Extended context | 2048+ |
| RoPE base (scaled) | 10000 * 4^(52/50) = about 57400 |
| Attention temperature | 0.1 * ln(4) + 1.0 = about 1.14 |

## Safety

- Education and tooling, not financial advice. Kronos is a probability
  model; its forecasts are leads, not guarantees.
- This skill never places an order. It produces trajectories and
  probabilities that feed `/trader-brain` for the final recommendation.
- No options, intraday leverage, derivatives, short selling or margin
  unless the config allows it and the user confirms.
