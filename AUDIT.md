# Trader skill pack audit

Review date: **2026-11-12**. Changes were made in the source workspace.
The audit covers the 15 skill entrypoints, their first-party Python helpers,
the shared utilities, the TradingView overlay and the local paper runners.
Third-party model training and the original course transcripts were not
independently reproduced.

## Outcome

The pack had several correctness failures that its original tests did not
exercise. The fixes prioritize cash/position integrity, reliable evidence,
chronological simulation, and truthful capability descriptions. The initial
suite contained 289 checks and failed on an overly restrictive root-layout
assertion. New regressions exercise the actual numerical and workflow failures.
Final integration results are recorded below.

This is a software-correctness improvement, not evidence that the trading
strategy is profitable or that longer model context predicts better.

## Findings and changes

### 1. Broker and risk controls

- Paper approval formerly printed instructions to call a live broker. Paper
  approval now records only a simulation and cannot record a live placement.
- Nonfinite numbers, booleans, malformed quantities, unknown brokers and
  invalid configuration could bypass checks or crash parsing. They fail
  explicitly. A bad limit price is not replaced by a convenient quote.
- Risk now reserves the actual limit-order amount. Projected cash reflects
  execution price while holdings are marked at the valuation quote; a limit
  fill cannot silently inflate account equity.
- Live tickets require fresh per-symbol quote timestamps, a recent risk
  result and unchanged configuration/portfolio/price inputs. A newly written
  cache file does not refresh an old quote.
- Later batch tickets cannot rely on the unconfirmed proceeds or holdings of
  earlier proposals. Pending execution reconciliation blocks reuse.
- Corrected Dhan/SmartAPI product enums. Real instrument IDs are required for
  live approval; lookup placeholders are not executable tickets.
- Approval replies with contradictory quantities/prices fail. A broad or
  ambiguous yes does not authorize a changed order.
- Fills require unique execution IDs and are checked against quantity,
  available cash and FIFO lots. Replaying a fill cannot duplicate holdings.
  Order submission and actual execution remain distinct events.
- Broker accounting supports funded long positions. Legacy short/margin flags
  cannot authorize a position that the portfolio model cannot represent.

Key files: [risk](trader-risk/check.py), [broker](trader-broker/ticket.py),
[execution regressions](tests/test_execution_regressions.py).

### 2. Market data, alerts and shared utilities

- Corrected rupee formatting: fractions were previously rounded into the
  whole rupee and then used again, producing wrong amounts, especially for
  negative values. Money rounds once with a consistent decimal rule.
- Numeric parsing rejects NaN, infinity and booleans.
- NSE query symbols such as M&M are escaped correctly. Index aliases map to
  index tickers, rather than nonexistent equity symbols. NSE data cannot be
  requested as a BSE quote.
- Replaced the five-second candle heuristic with actual provider close times
  or interval duration. Completed bars remain available; forming bars are
  excluded. Naive legacy candle timestamps are explicitly interpreted as IST.
- Binance history requests now page within its 1,000-bar request limit,
  allowing longer research windows without an invalid oversized request.
- Removed the nonexistent Binance USDINR request and fabricated fallback
  exchange rate of 84. Conversion uses an identified, age-checked Yahoo
  USD/INR proxy and explicitly assumes USDT tracks USD. Failed conversion
  uses an identified alternate source or reports failure.
- Quote caches preserve individual source/quote/fetch timestamps. Corrupt
  files are reported instead of erased during merging. State writes use
  atomic replacement and reject nonfinite JSON output.
- Percentage alerts no longer use today's opening price as a substitute for
  yesterday's close. Repeated alerts deduplicate by IST day, including after
  midnight. Rules without explicit IDs retain separate thresholds.
- Verified the regular-session 2026 holidays with NSE. January 15 was the
  Maharashtra municipal election closure. Unsupported calendar years do not
  become assumed trading days. Special Muhurat sessions are not modeled.

The helper remains copied into every folder for standalone core commands.
[The synchronization script](scripts/sync_shared_utils.py) and a hash equality
check prevent those copies from drifting.

### 3. Portfolio, screening and tax arithmetic

- Fixed fractional crypto allocations subtracting the cost of a full coin.
- Enforced maximum order amounts, including untracked-position sales in
  rebalancing. Machine-readable share quantities no longer contain commas.
- Rejected inconsistent lots, duplicate identities, negative/nonfinite values
  and fractional equity holdings. Same-date FIFO lots keep execution order.
- Empty sizing/harvesting/rebalance results requested with a write no longer
  leave stale executable proposals behind.
- Corrected quarterly parsing, zero profit handling, missing EPS formatting,
  and TTM calculations with missing/nonconsecutive quarters.
- Screening handles missing/nonfinite data and validates operators, bounds
  and ranking weights. Binary-search percentile ranking replaces repeated
  scans of the sorted candidate list.
- Added brokerage itself to estimated friction. Current-year short losses
  can offset long gains; long losses cannot offset short gains.
- Sale tax is computed incrementally against recorded fiscal-year outcomes.
  Harvesting includes the entire FIFO prefix and requires eligible recorded
  gains before generating orders. Multiple proposals cannot reuse the same
  gains to claim duplicated savings.
- Partial FIFO sales are evaluated at relevant tax boundaries, so a useful
  small harvest is not rejected because selling the whole lot costs too much.
  Numeric and string lot identifiers are normalized consistently when booking
  a sale, preventing cash credits without a matching reduction in shares.
- Tax-year summaries no longer require an unrelated portfolio file. Tax
  estimates disclose omitted taxpayer-specific adjustments and charges.

Key regression coverage: [data and portfolio tests](tests/test_data_regressions.py).

### 4. Disclosure and news reliability

- Investor-name ambiguity is surfaced. A substring match alone does not
  establish beneficial ownership. Coverage failures do not become an empty,
  apparently complete investment history.
- Fixed reporting-window filtering, historical block fallback, duplicate
  observations, cross-quarter aggregation and contaminated JSON output.
- Removed invented dates and noon timestamps. Date-only disclosures remain
  date-only; unknown timing is explicit.
- Distinct filings with the same subject remain distinct. RSS identifiers
  are no longer truncated into collisions, and only displayed records are
  marked as seen.
- Removed obsolete rupee reporting thresholds and misleading descriptions
  of PIT/SAST scope and delay. Current exchange/SEBI circulars control those
  definitions; disclosed transactions do not reconstruct a full portfolio.

### 5. SMC analysis and the decision brain

- Structure events now process bars chronologically. A pivot is usable only
  after its confirmation bars arrive; appending future data cannot rewrite
  earlier structure events.
- Corrected order-block geometry, price-based extreme selection, block
  invalidation and mitigation. M4 requires a real price overlap.
- Previous-day high/low now aggregate the prior dated session. Opening-range
  calculations are restricted to the latest session. Sell OTE uses premium.
- Incomplete bars and malformed OHLC cannot become fallback analysis data.
  Removed fabricated 50-95% success probabilities from emitted candidates.
- The brain uses the same entry/stop/target geometry for forecast and proposal,
  includes indicative costs in reward/risk, and rejects invalid directions.
  A target whose reward is consumed by costs cannot produce a buy proposal.
- Unknown BTC regime or missing crypto forecast evidence cannot pass the
  crypto entry gate. Missing structure returns an explicit avoid/wait result.
- Index, crypto, zero-quantity and holdings-unverified sell analyses do not
  emit an equity broker payload.
- The CLI explicitly reports that institutional/news feeds are not integrated
  into its decision. Having a skill installed is not evidence from that feed.
- Related five-minute paper history does not validate the brain's separate
  timeframe or OTE entry policy; it is displayed without a support claim.

### 6. Kronos and shadow outcomes

- Corrected token-window overlap, chronological feature alignment at context
  rollover, device placement and normalization/denormalization. Forecast
  output price units are now distinct from normalized model arrays.
- Cache keys include input contents, timestamps, market, model and sampling
  settings. Direction compares the forecast with the actual observed close.
- Default context is the upstream training length of 512. Context extension
  remains an optional experiment; no predictive benefit is asserted. Removed
  the claim that attention-temperature compensation was actually applied.
- Hard-stop wick breaches count as stop events. Same-bar stop/target paths
  are treated conservatively. Planned-limit samples must reach entry before
  earning a target outcome and expose fill probability as well as conditional
  and unconditional target frequencies. Existing-position callers can use
  explicitly already-filled semantics. All frequencies remain uncalibrated.
- Fixed one symbol being graded with another symbol's candles, duplicate
  setup entries and TP1 exits being overwritten by later bars.
- New shadow hypotheses start pending and fill only on a later eligible
  candle. Repeated polling does not advance expiry or grade a candle twice.
  A wick-only entry cannot claim favorable motion from before the fill.
- State belongs to the selected project, with a writer lock. A loaded
  predictor is reused in the loop. Corrected statistics exclude unverified
  legacy observations. Calibration output is descriptive, not automatic
  model fitting.

Key regression coverage: [advanced tests](tests/test_forecast_regressions.py).

### 7. TradingView and packaging

- Replaced invalid Pine colors, inverted bullish gap arithmetic and reversed
  box coordinates. The overlay uses completed-day levels, confirmed event
  timing and bounded zone objects. Display switches do not alter its alerts.
- Removed misleading full-model labels and the implied Kronos integration.
  This is now an explicitly limited visual research overlay. It requires
  compilation in TradingView; no Pine runtime was available for this audit.
- Shortened broad skill descriptions and repetitive workflow text. Removed
  claims of complete course parity and guaranteed success. Historical source
  notes remain as provenance, with a clear limitation header.
- Moved legacy argument hints under portable skill metadata. All 15 skill
  definitions pass the skill validator.
- Repaired NUL-corrupted ignore rules, added runtime-output exclusions and
  removed two committed generated Python bytecode files. Existing user
  journals and report contents were not rewritten.
- Added complete basic and optional model dependency lists. Corrected
  manifest skill count, stale repository links and license metadata to match
  this checkout while retaining third-party licenses.

### 8. Legacy paper runners

- Fixed the missing risk-module import and a nonexistent package import that
  silently disabled checks. Unknown BTC evidence cannot become a bullish pass.
- Protective exits execute before an entry pause. Consecutive-loss counting
  uses the trailing loss streak, not every historical losing trade.
- Exits use fresh sampled prices rather than replaying high/low movements
  that happened before the position existed. These observations remain a
  coarse paper approximation; unobserved price paths are not invented.
- Corrected time-aware restart recovery, total elapsed duration, an undefined
  final-close timestamp, and persistence of cooldowns, prices and trade history.
  Malformed saved state fails explicitly instead of resetting starting cash.
- The 10-hour runner uses a fresh output directory and no longer overwrites
  the orchestrator's ledger or prior reports. State snapshots are atomic.
- The NSE runner respects holidays and its entry/closing cutoffs, no longer
  applies crypto-only correlation/fee rules, and labels intraday tax as
  slab-dependent. Simplified VDA tax does not offset losses against gains.
- Added focused offline [runner checks](tests/test_paper_runner_regressions.py).
  No long-running session was launched or historical journal recalculated.

## Research used

Sources were read during the review on 2026-11-12. Community reports were used
as investigation leads, not proof of accuracy or as instructions to execute.

| Source | Application |
| --- | --- |
| [Kronos upstream README](https://github.com/shiyu-coder/Kronos/blob/master/README.md) | 512-context model contract, timestamp inputs and optional dependencies |
| [Kronos issue 90 and maintainer response](https://github.com/shiyu-coder/Kronos/issues/90) | Longer lookback is not monotonically better; evaluate context across held-out data |
| [Kronos issue 422](https://github.com/shiyu-coder/Kronos/issues/422) | Unresolved normalization/mean-reversion report; motivation to check units and avoid accuracy claims |
| [Freqtrade backtesting assumptions](https://www.freqtrade.io/en/stable/backtesting/#assumptions-made-by-backtesting) | OHLC path ambiguity, stop/target ordering, lower-timeframe evaluation and real-execution limits |
| [Freqtrade lookahead analysis](https://www.freqtrade.io/en/stable/lookahead-analysis/) | Chronological evidence, future-data leakage and limitations of finite test coverage |
| [Binance Spot API](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md#klinecandlestick-data) | Kline close-time field and maximum 1,000 records per call |
| [NSE holiday feed](https://www.nseindia.com/api/holiday-master?type=trading) | Regular-session 2026 closures and the January 15 election label |
| [NSE market timings](https://www.nseindia.com/products-services/equity-market-timings-holidays) | Muhurat special-session caveat |
| [Kite Connect orders](https://kite.trade/docs/connect/v3/orders/) | Payload enums; submitted order IDs do not prove fills |
| [DhanHQ orders](https://dhanhq.co/docs/v2/orders/) | Product enums, instrument identifiers and order fields |

Reddit's public API and old Reddit search both returned HTTP 403 during the
review. No Reddit thread content was available, so no Reddit-derived result
is claimed. Search-engine challenge pages were also excluded as evidence.

## Remaining limits

- **Strategy quality:** No live/prospective trading experiment, held-out market
  benchmark, trained calibration or profitability claim is established here.
- **Course coverage:** This is a partial SMC heuristic. Full multi-timeframe
  M3 confirmation, all course block categories and complete weekly liquidity
  coverage are not implemented. Source rule counts do not prove coverage.
- **Execution:** Delayed candles cannot establish actual fill order, queue
  position, liquidity, slippage or broker acceptance. Stops shown in analysis
  are not protective broker orders.
- **Data:** Offline fixtures verify handling, not live API reliability,
  consolidated/standalone filing completeness or provider stability.
- **Taxes:** Base-rate estimates omit taxpayer-specific adjustments, cess,
  surcharge, grandfathering/corporate actions and unprovided costs. A
  portfolio update and tax-log update are separate atomic files, not one
  multi-file transaction. Rebuy dates require a market-calendar check.
- **Crypto:** FX conversion assumes USDT=USD and uses a current USD/INR proxy
  across the fetched window. It does not reconstruct historical INR FX
  returns or validate exchange precision/minimum-order filters.
- **Concurrency:** Use one portfolio writer. Atomic replacement prevents a
  torn file but does not serialize arbitrary independent programs. The
  self-tester's lock needs inspection after a crash.
- **Pine:** Reviewed and corrected as source; compilation/rendering still
  needs the TradingView editor.
- **Deployment:** Updated files are in this source checkout and the 15 installed
  skill folders under `C:/Users/Neil baranwal/.agents/skills`. Existing model
  files and mutable installed state were not replaced. Reload skill discovery
  in the host if it still shows old instructions.

## Measured performance

The screener ranking function was compared with the original Git version on
3,000 synthetic companies with two complete ranking metrics, using the median
of three runs on this machine (Python 3.13.2). Input values were deterministic:
`pe=(i*37)%997` and `growth=(i*19)%199`.

| Measurement | Original | Revised |
| --- | ---: | ---: |
| Ranking time | 1.363 seconds | 0.036 seconds |
| Result scores | Same | Same |

This was approximately **37.9 times faster for that ranking workload**.
It does not measure live feed latency, neural inference or trading accuracy.
Instruction text is also shorter; final counts appear in verification below.

## Final verification

- **442 automated checks passed**, with **zero failures, errors or skips**.
  The consolidated run disabled network connections in the test process;
  fixture and subprocess workflows were offline. The test runner reported
  8.698 seconds, with 12.352 seconds including initial discovery/imports.
- **154 new regression checks** cover shared utilities (23), data/portfolio
  calculations (38), forecasting and chronology (43), execution (36), and
  legacy runners (14). One old wording-only disclaimer check was removed;
  documentation assertions no longer require repeated boilerplate or reject
  normal runtime files. Existing expectations that encoded incorrect behavior
  were corrected alongside numerical regression cases.
- **All 15 skill definitions pass validation.** Local Markdown links resolve,
  Python sources parse, and the whitespace check passes with Windows line
  endings recognized.
- The 15 shared helper copies match. Installed synchronization compared the
  existing files against the reviewed original code and app-name substitutions,
  backed up every overwritten file, and verified all **48 copied files**.
- Backup directory:
  `C:/Users/Neil baranwal/.codex/backups/trader-skill-20261112-110033`.
  Its `manifest.json` records before/after hashes.
- Final entrypoint text fell from **13,167 to 7,243 words (45.0%)**;
  always-visible skill descriptions fell from **2,042 to 551 words (73.0%)**. These are text counts, not measured token
  usage or model-quality scores.
- An additional deterministic tax exercise compared 500 generated portfolios
  against exhaustive whole-share FIFO search. The 358 eligible cases matched
  the best net benefit within one paisa.
- No live order, long-running paper session, model-weight download, trained
  forecast evaluation, or TradingView execution was performed.
