---
name: trader-alerts
description: >-
  Price Alerts on the IST clock. Rings when a price target, a stop or
  the opening bell hits: above / below / stop rules, percent moves from
  the previous close, and the NSE opening bell at 09:15 IST after the
  09:00 pre-open window, each ringing once so you are not spammed.
  Knows NSE hours (09:15 to 15:30 IST, Monday to Friday) with the 2026
  NSE trading holidays, fetches free delayed quotes (Yahoo Finance with
  the .NS or .BO suffix added per exchange, or NSE India's own quote
  feed with the circuit limits trader-risk reads) one symbol at a time,
  and writes trader/prices.json for the other skills. Use when the user
  says "alert me when", "tell me if RELIANCE hits", "set a stop",
  "price target", "watch my stocks", "is the market open", "when does
  the NSE open", "get me prices", or to refresh prices before sizing,
  risk or tax.
argument-hint: "[NSE symbol] [price]"
---

# trader-alerts

Price Alerts watches the numbers so the user does not have to. An alert
is information, never an order: when a stop rings, nothing is sold. If
the user wants to act, the normal path runs (size, risk, their yes).

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md
lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/alerts.py" clock                         # NSE open or closed, next open
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote RELIANCE TCS --write     # -> trader/prices.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote --holdings --write      # portfolio + targets symbols
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol RELIANCE --above 2800
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol TCS --stop 3800 --note "my stop"
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol INFY --pct 3
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --opening-bell
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check                          # exit 0 = something rang
python3 "${CLAUDE_SKILL_DIR}/alerts.py" list
python3 "${CLAUDE_SKILL_DIR}/alerts.py" reset reliance-above-2800
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/alerts.json` | the rules (`alerts.example.json` in this folder) |
| `trader/state/alerts.json` | which rules rang and when, so each rings once |
| `trader/prices.json` | the latest quotes, merged in, for trader-budget, trader-risk, trader-tax and trader-rebalance |

## Rule types

| type | rings when | rings again |
| --- | --- | --- |
| `above` | price at or above `price` | after `reset`, or on its own if `"rearm": true` and the price fell back |
| `below` / `stop` | price at or below `price` | same |
| `pct_move` | moved `pct` percent from the previous close (or `ref`), optional `direction` up or down | once per day at most |
| `opening_bell` | the NSE regular session opened (09:15 IST) | once per trading day |

## Quotes

- `yahoo` (default): Yahoo Finance's chart endpoint with the exchange
  suffix added at fetch time, so RELIANCE becomes RELIANCE.NS (NSE) or
  RELIANCE.BO (`--exchange BSE`), one request per symbol, half a second
  apart. The files in `trader/` keep clean NSE symbols.
- `nse`: NSE India's own quote feed
  (`/api/quote-equity?symbol=<SYM>`) on a warm browser-like session.
  It carries the upper and lower circuit limits, which trader-risk
  reads from `trader/prices.json` to block limit orders outside the
  band.
- Free quotes are delayed. They are fine for alerts and for checking
  sizes, not for timing an order. The broker's price is the one that
  fills.

## The NSE clock

Pre-open call auction 09:00 to 09:15 IST, regular session 09:15 to
15:30 IST, Monday to Friday. India has no daylight saving, so IST is a
fixed UTC+5:30 the tool works out without time zone files. Closed on
the 2026 NSE trading holidays:

- 2026: Jan 15 (Makar Sankranti), Jan 26 (Republic Day), Mar 3 (Holi),
  Mar 26 (Ram Navami), Mar 31 (Mahavir Jayanti), Apr 3 (Good Friday),
  Apr 14 (Ambedkar Jayanti), May 1 (Maharashtra Day), May 28 (Bakri Id),
  Jun 26 (Muharram), Sep 14 (Ganesh Chaturthi), Oct 2 (Gandhi Jayanti),
  Oct 20 (Dussehra), Nov 10 (Diwali Balipratipada), Nov 24 (Guru Nanak
  Jayanti), Dec 25 (Christmas).

For any other year it says the holiday list is unknown; check
nseindia.com.

## Steps

1. Ask what to watch, in the user's words ("tell me if Reliance drops
   under Rs 2,400"), and add the rule. Confirm it back: symbol, type,
   level.
2. Run `check` now, and on a schedule if the user wants (a scheduled
   task or cron, every 15 minutes in market hours is plenty). Each run
   fetches only the symbols in the rules and rings each alert once.
3. Tell the user what rang in one line each. If they want to act, send
   them to sizing and `/trader-risk`. Never act for them.

## Example (the bundled demo portfolio)

After the copy portfolio is bought, `add --opening-bell`,
`add --symbol RELIANCE --above 2800`, and
`add --symbol HDFCBANK --stop 1750`. On 2026-10-21 RELIANCE closed at
Rs 2,500 and HDFCBANK at Rs 1,800, so `check` that evening prints
"Nothing hit" and exits 1. At 09:15 the next morning the opening bell
rings once.

## What it never does

It never places, cancels or changes an order, never claims a quote is
real time, and never predicts where a price is going.

## Safety

- Education and tooling, not financial advice. An alert is a fact about
  a price, not a signal to trade.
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
