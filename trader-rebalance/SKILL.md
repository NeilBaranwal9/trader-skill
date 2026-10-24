---
name: trader-rebalance
description: >-
  Rebalancer for India. Brings the portfolio back to its target weights
  when it drifts: values every holding at current prices in INR, works
  out each stock's drift from its target in percentage points, trades
  only the stocks outside a band (default 5 points), keeps the cash
  buffer and the per-stock cap, skips tiny trades, sells before it buys,
  and writes whole-share-only trades (NSE and BSE sell no fractional
  equity shares) to trader/orders.json as proposals. Use when the user
  says "rebalance", "my portfolio drifted", "bring it back to the
  targets", "I added money", "the new bulk deals changed the weights",
  "am I overweight", or on a schedule (monthly or quarterly) after
  /trader-copycat updates the targets.
argument-hint: "[band in points]"
---

# trader-rebalance

The Rebalancer keeps the portfolio looking like the plan. Prices move,
new money arrives and a fresh deal window changes the weights; this
skill finds the stocks that drifted too far and proposes the trades
that bring them back. It writes proposals only: trader-risk checks
them and trader-broker asks the user yes or no for each one.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md
lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/rebalance.py"                    # the drift table, no files written
python3 "${CLAUDE_SKILL_DIR}/rebalance.py" --band 5 --write   # proposals -> trader/orders.json
python3 "${CLAUDE_SKILL_DIR}/rebalance.py" --sell-untracked   # also sell holdings not in the targets
python3 "${CLAUDE_SKILL_DIR}/rebalance.py" --json
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/portfolio.json` | cash and positions (shares); same shape as trader-tax's `portfolio.example.json` |
| `trader/prices.json` | a price for every holding and every target (trader-alerts writes it) |
| `trader/targets.json` | the target weights (trader-copycat writes it) |
| `trader/config.json` | cash buffer, cap, min and max order, `rebalance_band_pct` |
| `trader/orders.json` | the proposals it writes with `--write`, sells first |

## How it decides

- **Account value** = cash + every holding at its price (INR).
- **Targets**: the weights renormalised over the stock sleeve (account
  minus the cash buffer), with no stock above `max_position_pct` of the
  account. The excess is shared out, the same way trader-budget does
  it, so a capped stock is not bought back over the cap every month.
- **Drift** = current percent of the account minus target percent.
- **Band**: only stocks drifting MORE than the band trade (default 5
  points). A trade takes the stock all the way back to its target. A
  small band means more trades; a wide band means fewer.
- **Sells first**, then buys. Buys only spend cash above the buffer; if
  there is not enough, all buys are scaled down by the same share.
- **Whole shares only**: every trade is floored to a whole number of
  shares, because NSE and BSE sell no fractional equity.
- Trades under `min_order_inr` are skipped. A trade over
  `max_order_inr` is cut to the max with a note to run again after it
  fills.
- **Untracked** holdings (not in the targets) are left alone and
  listed, unless the user asks to sell them with `--sell-untracked`.

## Steps

1. Refresh prices: trader-alerts `alerts.py quote --holdings --write`.
2. Run `rebalance.py` and show the drift table in plain words: which
   stocks are over or under, by how many points, and what it would
   trade.
3. Before any sell, run trader-tax (`lots.py sell SYMBOL SHARES`) and
   show what the sale would realize. Selling a winner can mean a tax
   bill under Section 111A or 112A.
4. If the user wants the trades: `rebalance.py --write`, then
   `/trader-risk`, then `/trader-broker`, one yes per order.

## Example (the bundled demo portfolio)

The copy portfolio bought on 2026-10-21 (RELIANCE Rs 1,25,000 capped,
TCS Rs 1,18,900, HDFCBANK Rs 88,200, ICICIBANK Rs 68,200, INFY
Rs 49,600, Rs 50,000 cash), valued at that day's closes, sits on its
targets: every drift is under a quarter point, so `rebalance.py` says
"Nothing is outside the band" and exits 1. If the user adds
Rs 2,00,000 of cash, the account is Rs 6,99,900 and the cap becomes
Rs 1,74,975. RELIANCE is then about 7.1 points under its target and
TCS about 6.7, both outside the 5-point band, so it proposes buying
19 RELIANCE, 11 TCS and 19 HDFCBANK shares, whole shares only,
leaving the Rs 69,990 buffer in cash. ICICIBANK and INFY are under
target too, but inside the band, so they wait.

## What it never does

It never places an order, never trades inside the band to chase small
differences, never sells holdings outside the targets unless asked,
and never says a rebalance will improve returns.

## Safety

- Education and tooling, not financial advice. A rebalance follows the
  user's own targets, not a forecast.
- Paper trading by default (`"paper": true`). Going live is the user's
  own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only
  when all three hold: trader-risk passed that exact order today, the
  user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on the MCP tool's own card because the order
  tool is set to "Needs approval". Never set an order tool to "Always
  allow".
- No options, intraday leverage, derivatives, short selling or margin
  unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop
  config, never in the chat.
