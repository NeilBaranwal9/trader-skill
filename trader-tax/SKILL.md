---
name: trader-tax
description: >-
  Tax Optimizer for Indian listed equity (FY 2026-27 rules). Tracks
  FIFO demat lots for every position (FIFO is mandated by the Income
  Tax Department for equity, so there is no lot selection), shows
  unrealized gains and losses by lot as intraday (speculative),
  short term (Section 111A at 20%) or long term (Section 112A at 12.5%
  above the Rs 1,25,000 exemption), works out what a sale would realize
  before you sell, and finds tax-loss harvesting candidates net of the
  estimated round-trip STT, exchange transaction charges, stamp duty and
  GST, so only what actually saves money is proposed. India has no
  wash-sale rule: harvested losses can be booked and the stock bought
  back the next trading day, before the March 31 FY end. Not tax
  advice. Use when the user says "what are my gains", "cost basis",
  "tax lots", "tax-loss harvest", "what would selling cost me in tax",
  "short or long term", "FIFO", "FY summary", or before selling
  anything.
argument-hint: "[NSE symbol]"
---

# trader-tax

The Tax Optimizer does the arithmetic on the user's demat lots so
nobody sells blind, under the Indian rules this pack encodes. It never
decides what is right for the user's taxes. **This is not tax advice**:
a chartered accountant decides what applies to them. Say that once,
early, in every answer that uses this skill.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md
lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/lots.py" report --lots            # every lot, term, gain or loss
python3 "${CLAUDE_SKILL_DIR}/lots.py" sell TCS 10 --price 4100 # what a FIFO sale realizes
python3 "${CLAUDE_SKILL_DIR}/lots.py" harvest --min-loss 1000  # candidates, net of friction
python3 "${CLAUDE_SKILL_DIR}/lots.py" harvest --min-loss 1000 --write
python3 "${CLAUDE_SKILL_DIR}/lots.py" fy                        # realized this FY + tax estimate
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/portfolio.json` | positions with lots: `{"id", "date", "shares", "cost"}` (cost = total basis in INR); shape: `portfolio.example.json` here |
| `trader/prices.json` | current prices (trader-alerts: `alerts.py quote --holdings --write`) |
| `trader/orders.json` | `harvest --write` replaces it with sell proposals |
| `trader/state/tax.json` | the realized sales it logs with `sell --record` |

Lots come from the fills trader-broker records (`ticket.py fill`), or
from the user's broker statement. If a position has shares but no lots,
ask for the purchase dates and costs. Never invent a cost basis.

## The rules it applies (listed equity, delivery, arithmetic only)

- **FIFO, always.** Sell orders match the oldest buy lots first, per
  demat account, as the Income Tax Department mandates. There is no
  hifo, no named-lot selection, and a loss lot behind a gain lot can
  only be reached by realizing the gain in front of it.
- **Holding period (Section 111A / 112A terms).** Bought and sold the
  same day: intraday, speculative business income at slab rates (the
  tool shows the number, never an estimate). Held 12 months or less:
  STCG, taxed at 20% under Section 111A. Held more than 12 months:
  LTCG, taxed at 12.5% under Section 112A on the net LTCG above the
  Rs 1,25,000 a year exemption. `report --lots` shows the date each lot
  turns long term.
- **No wash-sale rule.** India has no 30-day wash-sale statute for
  equity: a harvested loss can be booked and the stock rebought the
  next trading day, so `harvest` checks nothing but the numbers and
  says the rebuy date.
- **Friction, honestly counted.** A harvest only makes sense if the tax
  saved beats the round trip, so every candidate carries estimated STT
  (0.1% on delivery, buy and sell), exchange transaction charges
  (0.00297% a side), stamp duty (0.015% on the buy) and GST (18% on
  brokerage plus exchange fees). Only net-positive candidates become
  orders.

## Steps

1. Refresh prices, then `lots.py report --lots`. Show gains and losses
   by stock, and which lots are intraday, short or long term.
2. Before any sell (rebalance, a stop, a change of mind), run
   `lots.py sell` with the planned shares and show what it would
   realize, FIFO and with the estimated tax.
3. For harvesting: `lots.py harvest --min-loss 1000` (and `--min-pct`
   for a percent threshold). For each candidate show the loss, the
   short and long term split, the tax saved, the friction and the net
   saving; remind the user long-term losses save at 12.5% only against
   gains above the exemption, and to sell before March 31 (the FY end)
   for the loss to count this financial year.
4. Only if the user wants proposals: `harvest --write`, then
   `/trader-risk`, then `/trader-broker`, one yes per order.
5. After a sale fills, `lots.py sell ... --record` updates the lots and
   logs the realized result for the FY.

## Example (from the bundled demo data)

A HDFCBANK lot bought 2026-09-01 at Rs 1,900 now marks Rs 1,800:
`harvest` lists it as a Rs 6,000 short-term loss, saves about Rs 1,200
in tax at 20%, costs about Rs 240 in round-trip STT, exchange fees,
stamp duty and GST, and nets about Rs 960: proposed, with "buy it back
on or after 2026-10-22; sell before 2027-03-31 for the loss to count
this FY". An ICICIBANK lot at a loss behind a gain lot is not proposed:
FIFO would realize more gain than it books loss.

## What it never does

It never files anything, never applies slab rates to speculative income
(it shows the number), never tells the user what they owe, never places
an order, and never proposes a harvest that friction eats.

## Safety

- Not tax advice, and education and tooling, not financial advice.
  Check with a chartered accountant.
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
