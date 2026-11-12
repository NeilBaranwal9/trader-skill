---
name: trader-risk
description: >-
  Check proposed NSE/BSE equity orders against position, cash, size, product,
  quote freshness, circuit, duplicate and daily limits before broker approval.
  Use for risk checks, checking an orders file, or before trader-broker. A PASS
  checks configured limits; it does not establish suitability or authorize a trade.
metadata:
  argument-hint: "[path to orders.json]"
---

# Equity order risk checks

Run `check.py` from this skill folder, with the user's trading workspace as the
working directory. Resolve the actual installed folder; do not assume an agent
specific environment variable exists. All paths below are relative to that
working directory unless an explicit path is supplied.

```sh
python <skill-folder>/check.py --json
python <skill-folder>/check.py --orders trader/orders.json --no-write
```

## Inputs and output

| File | Purpose |
| --- | --- |
| `trader/orders.json` | Proposed orders, as a list or an object containing `orders` |
| `trader/config.json` | Budget, account mode and limits; example in trader-budget |
| `trader/portfolio.json` | Cash and holdings; absent means a fresh account funded by `budget` |
| `trader/prices.json` | Positive finite quotes and per-symbol source timestamps/circuit bands |
| `trader/state/broker.json` | Decisions, placed orders and confirmed fills |
| `trader/state/risk.json` | Verdicts, order/config fingerprints, check time, and account/quote snapshots |

Exit 0 means every order passed; exit 1 means a blocked order or invalid input.
Use `--no-write` for inspection. `--today YYYY-MM-DD` supports historical paper
fixtures; it cannot authorize a live ticket for a different actual IST day.

## Workflow

1. Read the proposals, configured limits and account. Refresh quotes for **both
   proposed symbols and existing holdings**. Do not replace missing market values
   with cost basis: this can materially distort available capacity.
2. Run the checker. Report each BLOCK and the specific cause. Do not change limits
   or quantities just to force a PASS. Apply changes the user has requested, then
   check the changed proposal again.
3. For a live account, each relevant symbol needs a source quote time within
   `max_quote_age_minutes` (default 20). The file's write time does not make an old
   quote fresh. `detail[symbol].time` accepts an aware ISO timestamp or NSE's
   `DD-Mon-YYYY HH:MM:SS` form, which is interpreted in IST.
4. Pass eligible tickets to trader-broker. Order fingerprints include instrument
   IDs, symbol, venue, side, quantity, product, type, validity and limit price.
   Changing configuration, holdings, quotes or an instrument ID requires a new
   check. Live broker approval also requires a recent risk record (default 15
   minutes, controlled by `risk_max_age_minutes`).
5. Execute in order, reconcile actual fills, and rerun risk against the current
   account before the next ticket. Later tickets cannot assume that an earlier
   sell filled. An accepted order ID is not proof of a fill.

## Implemented rules

- Quantities are positive whole shares; booleans, NaN, infinity and notional
  orders are invalid. Account amounts and limits must be finite and consistent.
- Supported venues are NSE/BSE **cash equity**. Every sell requires held shares.
  MIS requires `allow_intraday`. Short positions and borrowed-cash accounting
  are not implemented, even if `allow_short` or `allow_margin` is set. NRML/F&O
  routing is not implemented, even if `allow_fno` is set.
- A limit price must be positive and finite. Cash sizing uses the limit price,
  and supplied lower and upper circuit bounds are checked independently.
- Each passed order consumes simulated capacity for subsequent checks. The
  checker enforces minimum/maximum order amounts, cash buffer, position cap,
  blocked symbols, duplicate symbol/side and daily count. A 0% position cap means
  zero capacity; it is not silently replaced with 100%.
- Unconfirmed fills of previously placed orders block additional proposals until
  reconciled. Partial-fill updates do not count as multiple placed orders.

## Limits of a PASS

Symbol syntax is not an instrument lookup. Before live execution, confirm the
instrument, venue, tradable status, tick size and current funds with the broker.
Market-order value is an estimate at the supplied quote; slippage, fees,
settlement restrictions and exchange/broker rejections can change feasibility.
A PASS is neither a forecast nor the user's authorization.

This helper makes no network calls and places no orders. Paper mode is the
default. Preserve the user's mode and limits, and obtain explicit authorization
for the concrete live ticket through trader-broker.
