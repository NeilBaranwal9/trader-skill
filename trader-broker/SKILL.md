---
name: trader-broker
description: >-
  Order Executor for India. Places APPROVED orders through your broker
  MCP tool, one at a time, and never without your explicit yes. Shows
  each order as a plain-English ticket plus the exact JSON payload for
  Zerodha Kite Connect (kite-mcp-server), DhanHQ or Angel One SmartAPI,
  selected by "broker" in trader/config.json: exchange, tradingsymbol,
  transaction_type, an integer quantity (NSE/BSE sell whole equity
  shares only), product CNC, order_type and validity. Records your yes
  word for word, then the MCP tool's own Allow once / Deny card asks
  again. Covers setting up kite-mcp-server in Claude Desktop (keys in
  env vars, never in chat), DhanHQ and SmartAPI, and setting order
  tools to "Needs approval". Use when the user says "place the orders",
  "buy it", "execute", "send it to Zerodha", "connect Dhan", "set up
  Angel One", or after /trader-risk passes.
argument-hint: "[order number]"
---

# trader-broker

The Order Executor is the only skill in this pack that can lead to a
real order, so it is the strictest. An order reaches the market only
after three separate gates, every time, for every order:

1. **trader-risk passed this exact order today** (matched by fingerprint).
2. **The user typed an explicit yes for this one order** in the chat.
3. **The user clicked Allow once** on the MCP tool's own permission
   card, which appears because the order tool is set to "Needs
   approval".

Two yeses from the user, one PASS from the rules. No yes, no order.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md
lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ticket.py" show                     # every ticket, READY or not
python3 "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" result --index 1 --status placed --broker-id ID
python3 "${CLAUDE_SKILL_DIR}/ticket.py" fill --symbol RELIANCE --side buy --qty 50 --price 2500
python3 "${CLAUDE_SKILL_DIR}/ticket.py" log
```

`ticket.py` never talks to a broker. It renders tickets, checks that a
reply is a real yes for that order, and keeps the log in
`trader/state/broker.json`.

## Setup A: Zerodha Kite (kite-mcp-server, the default)

1. The user creates a Kite Connect developer app at developers.kite.trade
   and gets an API key and secret. Trading APIs are paid per Zerodha's
   current terms; say so.
2. The user installs `uv` (it provides `uvx`), from docs.astral.sh/uv.
3. In Claude Desktop: Settings > Developer > Edit Config. That opens
   `claude_desktop_config.json` (Windows:
   `%APPDATA%\Claude\`). The user adds the block from
   `claude_desktop_config.example.json` in this folder and types their
   own keys into the file:

```json
{
  "mcpServers": {
    "kite": {
      "command": "uvx",
      "args": ["kite-mcp-server"],
      "env": {
        "KITE_API_KEY": "paste your key here, in this file only",
        "KITE_API_SECRET": "paste your secret here, in this file only",
        "KITE_REDIRECT_URL": "http://127.0.0.1:8467/kite/login"
      }
    }
  }
}
```

   **Keys never go in the chat.** Never ask for them, never read this
   file back into the conversation, and if the user pastes a key anyway,
   tell them to delete that message and rotate the key in the developer
   console.
4. Restart Claude Desktop, complete the Kite login flow in the browser
   once, and set the tool permissions: Customize > Connectors (Settings
   > Connectors in older versions), open kite:
   - the order-placement tool: **Needs approval**. Never Always allow.
   - every tool that modifies or cancels anything (cancel order, exit
     position): Needs approval.
   - read-only tools (positions, holdings, quotes): Always allow is fine.
5. Zerodha has no paper-trading API, so `"paper": true` in
   `trader/config.json` means this pack stays a proposal engine: it
   records decisions and fills, and the live call only happens when the
   user has deliberately gone live.

## Setup B: DhanHQ or Angel One SmartAPI

Set `"broker": "dhan"` or `"broker": "angelone"` in
`trader/config.json`. `ticket.py` renders each broker's payload: DhanHQ
wants `exchangeSegment` (NSE_EQ), `transactionType`, `productType`
(CNC), `tradingSymbol`, `orderType` and `validity`, and its instrument
master supplies the `securityId`; SmartAPI wants
`tradingsymbol` (RELIANCE-EQ), `transactiontype`, `producttype`,
`duration` and `ordertype`, and its instrument master supplies the
`symboltoken`. The tool marks both fields where the id goes; the user's
MCP connector fills them from its own instrument master. Same rules:
Needs approval on every order tool, keys never in the chat.

## Steps, for each order

1. `ticket.py show`. Only READY tickets go to the user. A ticket that
   is NOT READY or BLOCKED goes back to `/trader-risk`.
2. Show ONE ticket and ask: "Place this order? Reply yes or no." One
   order per question. Never offer "yes to all".
3. Run `ticket.py approve --index N --reply "<the user's reply, word
   for word>"`. If it prints "Not recorded", the reply was not an
   explicit yes for this order (for example "sure", "yes to all", or a
   yes that names a different symbol or quantity). Ask again. Never
   turn a reply into a yes yourself.
4. Only after "Recorded your yes", call the broker MCP tool with
   exactly the JSON the ticket printed. The tool's card appears: Allow
   once or Deny.
5. Record what happened: `ticket.py result --index N --status placed
   --broker-id <id from the response>`, or `--status denied` if they
   pressed Deny, or `--status failed` with `--note` for an error. A
   failed order is not retried without a new check and a new yes.
6. When the fill is known, `ticket.py fill` adds it to
   `trader/portfolio.json` as a tax lot (whole shares only) for
   trader-tax. Then the next ticket.

## Example (the bundled demo run)

```
ORDER 1 of 5, PAPER account, zerodha
  BUY 50 shares of RELIANCE on NSE, CNC (delivery), market order, good for today
  READY: trader-risk PASS, waiting for your yes
  place_order (kite-mcp-server) will be called with exactly:
    {"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY",
     "quantity": 50, "product": "CNC", "order_type": "MARKET", "validity": "DAY",
     "price": 0, "variety": "regular"}
```

The user replies "yes". Claude records it, calls the broker MCP tool,
and the card reads "Allow once / Deny" with that exact payload and two
buttons. Allow once sends it to the broker.

## What it never does

- Never places an order without all three gates, and never two orders
  on one yes.
- Never places orders from a scheduled or background task: nobody is
  there to say yes.
- Never asks for, reads, stores or repeats API keys or passwords.
- Never switches `"paper"` to live. The user does that themselves.
- Never calls close-position, cancel-all, derivatives or intraday tools
  on its own.

## Safety

- Education and tooling, not financial advice. No order here is a
  recommendation, and nothing promises returns.
- Paper trading by default (`"paper": true`). Going live is the user's
  own decision. Zerodha, Dhan and Angel One have no true paper API:
  "paper" keeps this pack a proposal engine until the user says
  otherwise.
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
