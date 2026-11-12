# Trader Skill Pack

15 skills for Indian market research, portfolio calculations, delayed alerts,
and broker-ticket preparation, with experimental SMC and Kronos analysis.
Equity proposals use whole shares. Live orders require a current risk check
and explicit approval of the specific ticket. Paper mode stays local.

This repository is private; see [LICENSE](LICENSE). The vendored Kronos
project retains its own [license](trader-kronos/vendor/kronos/LICENSE).

## The skills

| Command | Purpose |
| --- | --- |
| `/trader-brain` | Assemble available structure and forecast analysis; disclose unavailable sources |
| `/trader-smc` | Compute selected, deterministic SMC playbook heuristics on completed candles |
| `/trader-kronos` | Sample Kronos forecasts; 512-bar context by default, larger context experimental |
| `/trader-orchestrator` | Track hypothetical limit setups and score completed candles in a paper ledger |
| `/trader-copycat` | Summarize disclosed NSE bulk/block transactions by investor |
| `/trader-pelosi` | Read SEBI PIT and SAST disclosures with their reported dates |
| `/trader-analyst` | Parse quarterly NSE/Screener financial metrics and comparable periods |
| `/trader-news` | Read announcements and public feeds; retain timestamp precision and deduplicate |
| `/trader-budget` | Allocate a budget subject to cash, concentration, and order-size constraints |
| `/trader-tax` | Estimate FIFO equity outcomes, transaction costs, and conditional harvest benefits |
| `/trader-alerts` | Fetch delayed quotes, check the NSE clock, and evaluate stored alerts |
| `/trader-risk` | Validate exact proposals, current inputs, capital, and execution constraints |
| `/trader-broker` | Prepare Zerodha, DhanHQ, or Angel One tickets; record decisions and unique fills |
| `/trader-screener` | Apply explicit rules to available metrics and report missing values |
| `/trader-rebalance` | Propose whole-share adjustments toward portfolio target weights |

## Installation

Use Python 3.10 or newer. Run commands from the portfolio's working directory:
relative `trader/` paths belong to that directory, not to the installed skills.
Each SKILL.md explains its CLI. On Windows use `python`; use `python3` if that
is your configured interpreter on another platform. Quote paths with spaces.

### Dependencies

The data, alert, budget, risk, broker, tax, and rebalance scripts use the
standard library. SMC and advanced numerical checks need:

```text
python -m pip install -r requirements.txt
```

For optional Kronos inference:

```text
python -m pip install -r requirements-kronos.txt
```

Choose a Torch build suitable for the machine. No GPU is required, but CPU
sampling can be slow. Model inference loads existing snapshots of
`NeoQuasar/Kronos-base` and `NeoQuasar/Kronos-Tokenizer-base` from
`~/.cache/kronos`. It does not silently download missing weights. If you want
the model, download both repositories to that cache with Hugging Face's
`snapshot_download(..., cache_dir=...)`, ideally selecting recorded revision
IDs. These are substantial downloads. Run the brain with `--no-kronos` when
the weights are not wanted. A missing model is reported as unavailable,
never replaced with a made-up forecast.

### Skill discovery

Copy the `trader-*` skill folders into the skill directory supported by your
agent. This repository's advanced skills import sibling skill folders, so
install the whole pack together when using the brain, Kronos, or orchestrator.
Core command folders carry their own shared helper and can be used separately.
Reload your agent's skills after installation according to that host's setup.

The source checkout is also directly usable:

```text
python trader-alerts/alerts.py clock
python trader-alerts/alerts.py quote RELIANCE TCS --write
python trader-brain/brain_cli.py inspect RELIANCE --budget 500000 --no-kronos
python trader-risk/check.py --help
python trader-broker/ticket.py --help
```

Run command help before constructing a workflow with custom file paths.
An alert rule is not an ongoing service; recurring alerts need the host's
scheduler or an explicitly configured runner.

## State and order handling

- Portfolio proposals and configuration live under `trader/` in the chosen
  working directory. Keep different portfolios in different working directories.
- The self-tester uses `trader/state/`, overridable with `TRADER_STATE_DIR`.
  Old example state bundled inside the skill folder is historical, unverified
  data; it is not silently imported as a validated track record.
- JSON replacement is atomic where state is updated. Atomic replacement does
  not make arbitrary concurrent portfolio writers safe. Run one writer per
  portfolio. The self-tester additionally guards its ledger with a writer lock.
- `paper: true` records simulations only. Live mode also requires current
  timestamped inputs and a matching risk snapshot, resolved broker instrument
  identifiers where required, and explicit user approval.
- An order ID means an order was submitted, not filled. Record actual executions
  with a unique `--fill-id`; use the broker order ID to reconcile partial fills.
  Repeated fills are rejected instead of double-counting shares and cash.
- The CLI prepares payloads and records outcomes. Only an explicitly authorized
  broker connector can submit a live order. A stop alert or analytical stop
  level does not itself create a protective order at the broker.

## What the analysis can establish

SMC labels are heuristics inspired by the supplied playbook. Course statements
about institutional intent or success rates are not empirical evidence.
Kronos sample frequencies are uncalibrated model outputs. Extending the context
with RoPE scaling does not establish better prediction accuracy. Use held-out,
chronological market evaluation before relying on any strategy result.

The brain reports unavailable institutional sources explicitly; the presence
of another skill on disk is not evidence that its live data was consulted.
Shadow limit setups remain pending until a later eligible candle reaches the
entry. Intrabar paths are unknown: stop/target collisions are scored
conservatively, and real liquidity, slippage, queue position, and execution
costs can produce different results.

Crypto OHLCV may be converted from Binance USDT using a labeled Yahoo USD/INR
proxy that assumes USDT tracks USD. This is an approximation for research,
not an executable USDT/INR quote. Missing or stale FX is not replaced by a
fixed exchange rate. The Indian equity broker path does not execute crypto.

## TradingView overlay

`trader-smc/SMC_Kronos_Master.pine` is a research overlay for confirmed swing
breaks, sweeps, FVGs, previous-day levels, directional OTE, and IST time windows.
Paste it into the TradingView Pine Editor and compile it there. The overlay
contains no Kronos model and does not reproduce all Python entry models.
Its pivots are delayed by the configured confirmation bars. The software audit
reviewed its source, but did not compile or run it in TradingView.

## Verification and maintenance

All repository checks use offline fixtures, synthetic paths, or mocked
responses; they do not place orders or require downloading model weights.

```text
python -m unittest discover -s tests -v
python scripts/sync_shared_utils.py --check
```

`trader-alerts/trader_india_utils.py` is the maintained source for the helper
copies. After changing it, run `python scripts/sync_shared_utils.py`, then the
checks. This preserves standalone core folders without silently diverging
network, currency, or candle handling.

See [AUDIT.md](AUDIT.md) for the 2026-11-12 findings, research sources,
validation results, and remaining limitations. Root `run_*` scripts are local
paper experiments, separate from the supported skill entry points. Existing
journals are not recalculated by the code audit.

## Safety

This is education and analysis tooling, not financial advice. No software
check proves a profitable strategy. Delayed public quotes, stale data,
incomplete filings, changing market rules, and model errors can affect
results. Tax outputs are estimates with explicit assumptions, not tax returns.
Confirm broker state and applicable rules before real execution.
