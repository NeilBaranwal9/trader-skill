---
name: trader-copycat
description: >-
  The Reverse Engineer for India. Reads the NSE bulk and block deal tape
  (the trades over 0.5% of equity or Rs 5 crore that must be reported to
  the exchange) and the Regulation 31 shareholding pattern, aggregates a
  superstar investor's net accumulation by symbol under the client names
  their trades settle as, and rebuilds it as weights you can copy. Then it
  writes trader/targets.json so the budget skill can size it to your
  money in whole shares. India has no 13F, so say what the deal tape
  cannot show, every time. Use when the user says "copy Damani", "copy
  Jhunjhunwala", "what is Kacholia buying", "reverse engineer this
  investor", "show me the bulk deals", "what did they buy this month",
  "copy the top 5", or names any Indian superstar investor or fund.
argument-hint: "[investor or fund] [--top N]"
---

# trader-copycat

Copying an investor in India starts with what the exchange makes public:
every bulk deal (over 0.5% of a company's equity shares or over Rs 5
crore, reported end of day) and every block deal (over Rs 5 crore, struck
in the block-deal window), each naming the settlement client, plus the
quarterly shareholding pattern every listed company must file under
Regulation 31 of the SEBI LODR Regulations. This skill reads those
straight from NSE India, aggregates an investor's net accumulation by
symbol, and turns it into target weights for your own account.

Tool in this folder (standard library Python, no keys; it keeps its old
filename, edgar13f.py, from the US edition, but there is no EDGAR and no
13F anywhere in it):

```bash
python3 "${CLAUDE_SKILL_DIR}/edgar13f.py" --help
```

NSE India blocks bare script requests with 403 Forbidden, so the tool
carries a browser-like session (cookies included) that warms itself
before every API call and refreshes automatically on a 401 or 403. No
API key, no signup, nothing to configure.

## What it writes

- `trader/targets.json`: the weights to copy, in the shape every other
  trader skill reads: `{ "source", "as_of", "weights": [ {"ticker",
  "name", "weight"} ] }`, weights in % with 2 decimals summing to 100
  over the kept symbols (keep the 2 decimals: budget sizing needs them),
  plus the net buy value, net shares, what was skipped and why, and the
  caveats.
- `filers.json` (bundled): well-known Indian superstars and
  institutions with the settlement client names their trades clear
  under (Radhakishan Damani, Rekha Jhunjhunwala and the Jhunjhunwala
  estate, Ashish Kacholia, Mukul Agrawal, Vijay Kedia, SBI Mutual Fund,
  HDFC Mutual Fund, LIC and more). Add your own rows.
- `symbols.json` (bundled): NSE symbols to company names, so the
  weights carry readable names.

`targets.example.json` in this folder is a full example run (the demo
dataset the tests use).

## The rules

- **Say how the data works, every time.** A bulk or block deal is one
  large trade, reported within two trading days. Say "deals from
  2026-09-21 to 2026-10-21" in every answer that uses them.
- **Say what it cannot show.** India has no 13F: no fund files a
  portfolio. The tape sees nothing held before the window, nothing
  bought or sold below the reporting threshold, and no reason for any
  trade. Never say "this is their portfolio"; say "this is their
  reported large-deal accumulation in the window".
- **The client entity, not the person.** Deals settle under account
  names like DAMANI SECURITIES AND FINANCE PVT LTD, not the person's
  name. Never say "Damani bought" when the tape only says that account
  traded.
- **Net, not gross.** The tool nets buys against sells per symbol; a
  symbol the client was a net seller in is never copied, and is listed
  as skipped.
- **Every number comes from NSE.** Quote the window. If a client name
  is only a partial match, say so.

## Step 1: find the investor

```bash
python3 "${CLAUDE_SKILL_DIR}/edgar13f.py" find damani
python3 "${CLAUDE_SKILL_DIR}/edgar13f.py" find jhunjhunwala
```

Matches the name, aliases and settlement client names in `filers.json`.
If nothing matches, ask the user for the exact client name they saw on a
deal and pass it to `--client`.

## Step 2: read the deals

```bash
python3 "${CLAUDE_SKILL_DIR}/edgar13f.py" bulk --client damani --days 30
python3 "${CLAUDE_SKILL_DIR}/edgar13f.py" block --client damani --days 30
python3 "${CLAUDE_SKILL_DIR}/edgar13f.py" holdings RELIANCE
```

`bulk` reads today's snapshot plus the historical bulk-deal window;
`block` reads the block-deal snapshot. `holdings` reads the Regulation
31 shareholding pattern for a symbol: promoters, FII, DII, government
and public, quarterly and aggregate (it names no single investor, and
promoter stakes can be pledged).

## Step 3: write the targets

```bash
python3 "${CLAUDE_SKILL_DIR}/edgar13f.py" copy damani --top 5 --out trader/targets.json
```

Net buys per symbol inside the window, renormalised to 100 over the
kept symbols. `--exclude TCS` leaves out what the user will not own,
`--min-pct 5` drops crumbs, `--days` widens the window. Show the table,
then hand off to `/trader-budget`.

## Example (the bundled demo run)

"Copy Damani, top 5, last 30 days." The window 2026-09-21 to 2026-10-21
nets to:

| # | symbol | net buys | copy weight |
| --- | --- | --- | --- |
| 1 | RELIANCE | Rs 79.69 lakh | 34.10 |
| 2 | TCS | Rs 56.01 lakh | 23.97 |
| 3 | HDFCBANK | Rs 42.00 lakh | 17.97 |
| 4 | ICICIBANK | Rs 32.00 lakh | 13.69 |
| 5 | INFY | Rs 24.00 lakh | 10.27 |

VSTIND is listed as skipped: a net seller in the window. Then: "These
are the reported large deals in that window under the Damani client
names, not a portfolio. Next, /trader-budget sizes them to your
budget."

## What it never does

- Never claims the investor still holds anything today, or why they
  traded.
- Never claims returns, or that copying an investor makes money.
- Never places an order. It writes target weights; sizing, risk checks
  and your yes come after.
- Never hammers NSE: one warm session, a pause between calls.

## Safety

- Education and tooling, not financial advice. Nothing in this pack is a
  recommendation to buy or sell anything.
- Paper trading by default (`"paper": true` in `trader/config.json`).
- Nothing places an order except `/trader-broker`, and only after
  `/trader-risk` passes AND the user types an explicit yes for that
  order in the chat, AND the broker MCP tool is set to "Needs approval"
  so its own "Allow once / Deny" card appears too. Never "Always allow"
  an order tool.
- No options, intraday leverage, derivatives, shorting or margin unless
  the config allows it and the user confirms.
- Deal data is trade-level, never a portfolio. Say so, every time.
