# Trader Skill Pack for OpenCode

15 OpenCode skills for the Indian equity market (NSE/BSE) that copy the
investors you trust, watch SEBI disclosures and the news, size every trade
to your budget in whole shares, and never place an order without your yes.

Includes the complete 11-Chapter SMC/ICT Trading Playbook as deterministic
code, a reverse-engineered Kronos-2K transformer forecaster extended to
2048+ candle context, a live self-testing engine, and a unified decision
brain that assembles everything into one recommendation.

**This is a private repository. Do not share, fork, or redistribute without
the owner's written permission. See LICENSE.**

## The 15 Skills

| Command | What it does |
| --- | --- |
| `/trader-brain` | Unified decision brain: assembles all skills into one recommendation with exact INR prices |
| `/trader-smc` | 11-Chapter SMC/ICT Playbook engine: BOS, CHoCH, IDM, FVG, order blocks, liquidity, ITH/ITL, dealing ranges, killzones, entry models M1-M5 |
| `/trader-kronos` | Kronos-base transformer (102.3M params) reverse-engineered to 2048+ context with Monte Carlo trajectory forecasting |
| `/trader-orchestrator` | Live self-testing engine: runs the playbook on real NSE data, logs shadow trades, auto-calibrates |
| `/trader-copycat` | NSE bulk/block deal superstar tracker: copy Damani, Jhunjhunwala, Kacholia, MFs and more |
| `/trader-pelosi` | SEBI PIT Reg 7(2) insider/promoter trade tracker |
| `/trader-analyst` | NSE quarterly results + Screener.in fundamentals in INR |
| `/trader-news` | SEBI Reg 30 announcements + Google News India + ET Markets + Moneycontrol |
| `/trader-budget` | Whole-share INR position sizing (NSE/BSE sell no fractional shares) |
| `/trader-tax` | FIFO demat lots, Section 111A STCG 20%, Section 112A LTCG 12.5%, tax-loss harvesting net of STT/GST |
| `/trader-alerts` | IST market clock (09:15-15:30), 2026 NSE holidays, price alerts, circuit limits |
| `/trader-risk` | Risk gate: whole shares, CNC delivery, circuit limits, buffer, daily limits |
| `/trader-broker` | Zerodha Kite / DhanHQ / Angel One order tickets with two-gate confirmation |
| `/trader-screener` | Screen companies against your own rules on NSE metrics |
| `/trader-rebalance` | Bring the portfolio back to target weights in whole shares |

## Installation

### Prerequisites

- Python 3.10 or newer
- OpenCode (or any agent that reads `~/.claude/skills/` or `~/.agents/skills/`)
- Internet access (NSE India and Yahoo Finance are read live)

### Step 1: Clone and Copy

```bash
git clone <this-repo-url> trader-skill
cp -r trader-skill/trader-* ~/.claude/skills/
```

On Windows (PowerShell):

```powershell
git clone <this-repo-url> trader-skill
Copy-Item -Recurse trader-skill\trader-* $env:USERPROFILE\.claude\skills\
```

### Step 2: Install Python Dependencies

The core skills (copycat, pelosi, news, budget, tax, risk, broker, alerts,
screener, rebalance) are pure standard library. The advanced skills need:

```bash
pip install numpy einops torch
```

| Package | Needed by | Size |
| --- | --- | --- |
| numpy | trader-smc, trader-kronos, trader-orchestrator, trader-brain | ~20 MB |
| torch (CPU) | trader-kronos (Kronos model inference) | ~200 MB |
| einops | trader-kronos (vendored Kronos dependency) | ~1 MB |
| pandas | trader-kronos, trader-orchestrator (DataFrame interface) | ~50 MB |

### Step 3: Download Kronos Model Weights (Optional)

The Kronos forecaster needs pretrained weights from HuggingFace. This is
optional: without it, the SMC engine, self-tester and brain all work, but
Kronos Monte Carlo forecasts are skipped.

```bash
python -c "
from huggingface_hub import snapshot_download
import os
cache = os.path.expanduser('~/.cache/kronos')
snapshot_download('NeoQuasar/Kronos-base', cache_dir=cache)
snapshot_download('NeoQuasar/Kronos-Tokenizer-base', cache_dir=cache)
print('Downloaded to', cache)
"
```

This downloads approximately 400 MB.

### Step 4: Restart OpenCode

OpenCode scans `~/.claude/skills/` on startup. Restart it so the 15 new
skills appear in your skill list.

### Step 5: Verify

Ask OpenCode:

```
Analyze RELIANCE
```

You should get a full intelligence packet with trend, structure, 3 B's,
dealing range, entry models and a recommendation.

## TradingView Setup (Optional)

The `trader-smc/SMC_Kronos_Master.pine` script draws the full SMC overlay
on your TradingView chart:

1. Open **TradingView Desktop**
2. Click **Pine Editor** (bottom panel)
3. Open `trader-smc/SMC_Kronos_Master.pine` from this repo
4. Copy the contents into the Pine Editor
5. Click **Save**, then **Add to Chart**

You'll see BOS/CHoCH/IDM labels, FVG boxes, order blocks with 50% mean
threshold lines, PDH/PDL, equal highs/lows, the dealing range with
premium/discount/OTE, IST killzone shading, and a live dashboard.

## Usage Examples

```
"Analyze RELIANCE with a budget of 500000"
"What's the SMC structure on BANKNIFTY 5m?"
"What does Kronos predict for TCS?"
"Copy Damani's top 5 bulk deals"
"Any insider trades in RELIANCE?"
"How did the self-tester perform?"
"What are my tax lots?"
"Is the market open?"
```

## Architecture

Each skill folder is self-contained (carries its own copy of
`trader_india_utils.py`) so you can copy any single folder and it works.

```
trader-brain/       SKILL.md, brain_cli.py, trader_india_utils.py
trader-smc/         SKILL.md, smc_engine.py, trader_india_utils.py,
                    playbook_rules_spec.json (167 rules),
                    PLAYBOOK_REFERENCE.md, PLAYBOOK_VERIFICATION.md,
                    SMC_Kronos_Master.pine (TradingView)
trader-kronos/      SKILL.md, kronos_extended.py, trader_india_utils.py,
                    vendor/kronos/ (cloned from shiyu-coder/Kronos)
trader-orchestrator/ SKILL.md, live_self_tester.py, trader_india_utils.py,
                    state/ (self_test_ledger.json, calibration_weights.json)
trader-copycat/     SKILL.md, edgar13f.py, filers.json, symbols.json, ...
trader-pelosi/      SKILL.md, ptr.py
trader-analyst/     SKILL.md, facts.py
trader-news/        SKILL.md, news.py
trader-budget/      SKILL.md, size.py, config.example.json
trader-tax/         SKILL.md, lots.py
trader-alerts/      SKILL.md, alerts.py
trader-risk/        SKILL.md, check.py
trader-broker/      SKILL.md, ticket.py
trader-screener/    SKILL.md, screen.py
trader-rebalance/   SKILL.md, rebalance.py
tests/              237 unit tests + offline fixtures
```

## Testing

```bash
cd trader-skill
python -m unittest discover -s tests -v
```

All 237 tests run offline on bundled fixtures. Expected output: `OK`.

## Safety

- **Not financial advice.** Everything here reads public data and does
  arithmetic.
- **No order is placed without your yes.** The two-gate confirmation
  (your explicit yes in chat, then the broker MCP's own Allow/Deny card)
  applies to every single order.
- **Paper by default.** `"paper": true` in the config.
- **No options, leverage, derivatives or short selling** unless you
  explicitly enable them.

## License

Proprietary. All rights reserved. See LICENSE. Do not use, copy, modify
or distribute any part of this Software without the prior express written
permission of the copyright holder.

Contact: neilbaranwal1104@gmail.com
