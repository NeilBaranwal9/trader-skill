---
name: trader-risk
description: >-
  Risk Manager for India. Checks every proposed order against your
  limits before it can reach the broker and blocks anything over them:
  blocked symbols, max order size, minimum order, max position percent
  after the fill, the cash buffer, margin, short sales, fractional
  quantities (NSE/BSE sell whole equity shares only), notional orders,
  intraday MIS and derivatives NRML products (off unless allowed in the
  config), limit prices outside the NSE circuit band, malformed
  orders, duplicates and a daily order limit. Prints PASS or BLOCK with
  the reason for each order and records the verdicts so trader-broker
  only shows an order that passed. Use when the user says "check my
  orders", "is this safe", "risk check", "does this break my rules",
  "can I place this", or before /trader-broker, always.
argument-hint: "[path to orders.json]"
---

# trader-risk

The Risk Manager is the gate between a proposal and the broker. Every
order written by trader-budget, trader-rebalance or trader-tax passes
through it. A BLOCK is final for that order: it does not go to the user
for a yes, and it does not go to the broker.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md
lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/check.py"             # trader/ files; writes trader/state/risk.json
python3 "${CLAUDE_SKILL_DIR}/check.py" --json
python3 "${CLAUDE_SKILL_DIR}/check.py" --no-write  # look without recording
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the proposed orders |
| `trader/config.json` | the limits (trader-budget ships `config.example.json`) |
| `trader/portfolio.json` | cash and holdings; if missing, a fresh account funded with the budget |
| `trader/prices.json` | needed to size share-count orders, value holdings and read the circuit band |
| `trader/state/broker.json` | what was placed today, for duplicates and the daily limit |
| `trader/state/risk.json` | the verdicts it writes, with a fingerprint of each exact order |

## The checks

Orders are checked in file order, as if each passed order had filled,
so a batch that is fine order by order but breaks a rule together is
caught.

| check | blocks when |
| --- | --- |
| format | no symbol, side not buy or sell, exchange not NSE or BSE, a fractional qty, a notional order, an unknown product, a limit order with no limit price, an unknown order type or validity |
| product | the product is not CNC: MIS (intraday leverage) needs `"allow_intraday": true`, NRML (derivatives) needs `"allow_fno": true`, and both are false by default |
| asset | a symbol that is not an NSE/BSE equity symbol; the `-EQ` suffix broker APIs use is normalised away |
| blocked | the symbol is on the `blocked` list |
| size | under `min_order_inr` or over `max_order_inr` |
| position | the stock would be over `max_position_pct` of the account after the fill |
| cash | the buy would leave less than the cash buffer, or need margin (`allow_margin` false) |
| short | a sell of more than you hold (`allow_short` false) |
| circuit | a limit price outside the NSE upper/lower circuit band when trader-alerts wrote it into `trader/prices.json` |
| duplicate | the same symbol and side twice in one batch, or already placed today |
| daily limit | more than `max_orders_per_day` placed today |

Warnings do not block, but say them to the user: a LIVE account, a
market order that carries a limit price it will ignore.

## Steps

1. Make sure `trader/prices.json` is fresh (trader-alerts:
   `alerts.py quote --holdings --write`). Share-count orders cannot be
   sized without a price, and the circuit band comes from the NSE
   quote.
2. Run `check.py`. Exit code 0 means every order passed, 1 means at
   least one was blocked.
3. Tell the user the result in plain words, order by order. For a
   BLOCK, give the reason and the fix (a smaller quantity, a different
   symbol, or a rule the user may decide to change). Never change a
   limit yourself.
4. If the orders change in any way, run the check again. trader-broker
   matches each order to its verdict by fingerprint, so an edited order
   is not ready until it passes again, and a verdict from yesterday
   does not count today.

## Example (the bundled demo run)

The five whole-share buys from trader-budget (RELIANCE 50, TCS 29,
HDFCBANK 49, ICICIBANK 62, INFY 31) on a fresh Rs 5,00,000 paper
account with the example config:

```
PASS  #1 buy RELIANCE 50 shares
PASS  #2 buy TCS 29 shares
PASS  #3 buy HDFCBANK 49 shares
PASS  #4 buy ICICIBANK 62 shares
PASS  #5 buy INFY 31 shares
5 passed, 0 blocked. Cash after the passed orders: Rs 50,100 (paper account).
```

RELIANCE lands exactly on the 25% cap (Rs 1,25,000 of Rs 5,00,000),
which is allowed. A sixth order is blocked three ways: it would dip
into the Rs 50,000 cash buffer, put RELIANCE over its 25% cap, and
repeat RELIANCE in the same batch. A 2.5-share order is blocked
outright: NSE and BSE sell whole equity shares only.

## What it never does

It never places an order, never edits an order to make it pass, never
loosens a limit, and never treats a PASS as the user's yes. A PASS only
means the order is allowed to be shown to the user.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check,
  not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's
  own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only
  when all three hold: trader-risk passed that exact order today, the
  user typed an explicit yes for that one order in the chat, and the
  broker MCP tool is set to "Needs approval" so its own "Allow once /
  Deny" card appears too. Never set an order tool to "Always allow".
- No options, intraday leverage, derivatives, short selling or margin
  unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop
  config, never in the chat.
