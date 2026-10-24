---
name: trader-budget
description: >-
  Budget Manager for India. Sizes every position to your budget in
  rupees before anything is bought: keeps a cash buffer, caps any one
  stock (the excess is shared out to the others), drops slices under
  your minimum order, and buys WHOLE SHARES ONLY because NSE and BSE
  do not sell fractional equity shares, so every quantity is a strict
  positive integer. Writes the proposed buy orders to
  trader/orders.json in the Indian broker proposal shape (symbol,
  exchange, integer qty, product CNC, order type, validity). Nothing
  is placed. Use when the user says "I have Rs 5,00,000", "size my
  trades", "how much of each should I buy", "manage my budget", "split
  my money", "keep 10% in cash", "no stock over 25%", "set my rules",
  or after /trader-copycat writes targets with symbols like RELIANCE,
  TCS, HDFCBANK.
argument-hint: "[budget in rupees]"
---

# trader-budget

The Budget Manager turns "copy this portfolio" into "buy exactly this
many shares of each", inside rules the user sets once. It writes
proposals only. trader-risk checks them and trader-broker asks the user
yes or no for each one.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md
lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py"                        # trader/targets.json + trader/config.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --budget 500000 --write
python3 "${CLAUDE_SKILL_DIR}/size.py" --prices trader/prices.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --weights RELIANCE=34.1,TCS=23.97 --json
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/config.json` | the rules (start from `config.example.json` in this folder) |
| `trader/targets.json` | the weights to copy, written by trader-copycat (`targets.example.json` here) |
| `trader/prices.json` | a price for every kept symbol; whole shares cannot be sized without one (trader-alerts writes it) |
| `trader/orders.json` | the proposed buy orders it writes with `--write` |

## Step 1: set the rules once

If `trader/config.json` does not exist, copy `config.example.json` into
`trader/config.json` and ask the user for each value in plain words:

- **budget**: how much money this is for, in rupees. Only money they
  can afford to lose.
- **cash_buffer_pct**: how much stays in cash (default 10).
- **max_position_pct**: the most any one stock may be, as a percent of
  the budget (default 25).
- **max_order_inr** and **min_order_inr**: the biggest and smallest
  single order (2,00,000 and 500 in the example).
- **exchange**: NSE or BSE (default NSE).
- **whole_shares_only**: always true; NSE and BSE sell whole equity
  shares only, so a `"fractional": true` config is refused outright.
- **blocked**: symbols they never want to own.
- Keep **paper** true until they have watched it work.

## Step 2: size it

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py" --write
```

The maths, in order: the cash buffer comes off the top; the weights
are renormalised to 100 over the stocks that are left; any stock over
the cap is pinned at the cap and its excess shared over the others by
weight until nobody is over; every slice becomes floor(slice / price)
whole shares, and the leftover cash buys one more share at a time for
the stock furthest below its slice; a slice under the minimum order is
dropped and its weight shared out. Money that cannot be invested
(every stock at its cap, prices that do not divide evenly) is shown as
"left idle", never hidden.

## Step 3: show the user

Show the table: symbol, weight, rupees, whole shares, which stock hit
the cap, the cash buffer and what is left idle. Say where the weights
came from and how old they are (bulk deals are a window, not a
portfolio). Then hand over to `/trader-risk`.

## Example (the bundled demo run)

Net NSE bulk-deal buys for Damani, top five, on a Rs 5,00,000 budget
with a 10% cash buffer and a 25% cap:

| stock | rupees | shares | |
| --- | --- | --- | --- |
| RELIANCE | Rs 1,25,000 | 50 | capped at 25% |
| TCS | Rs 1,18,900 | 29 | |
| HDFCBANK | Rs 88,200 | 49 | |
| ICICIBANK | Rs 68,200 | 62 | |
| INFY | Rs 49,600 | 31 | |
| cash buffer | Rs 50,000 | | |
| left idle | Rs 100 | | whole shares do not divide evenly |

The first order it writes is
`{"symbol": "RELIANCE", "exchange": "NSE", "side": "buy", "qty": "50",
"product": "CNC", "type": "market", "time_in_force": "day"}`. Keep the
weights to two decimals or more: rounding earlier can move a slice by
a share.

## Rules

- Proposals only. This skill never calls a broker tool.
- Never size money the user has not said is for this. Ask for the budget.
- Every number comes from the config, the targets or the prices.
  Nothing is guessed.
- Whole shares only, always: if a price is missing, say so and refresh
  `trader/prices.json` rather than inventing one.
- No projections: never say what the positions will be worth or earn.

## What it never does

It never places, approves or schedules an order, never raises a limit on
its own, and never sizes options, intraday leverage, derivatives or
short positions.

## Safety

- Education and tooling, not financial advice. Nothing here predicts
  prices or promises returns.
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
