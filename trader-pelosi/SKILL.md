---
name: trader-pelosi
description: >-
  The Indian Insider and Promoter Tracker. Reads the stock trades that
  promoters, promoter groups, directors, designated persons and KMPs of
  listed companies must disclose to the exchange under SEBI's Prohibition
  of Insider Trading Regulations (Regulation 7(2)) within two trading
  days, straight from NSE's insider-trading feed, plus SAST Regulation 29
  filings for stake changes past the promoter thresholds. Alerts once
  per new disclosure, flags trades in stocks you hold, and hides
  off-market transfers, ESOPs, gifts and pledges by default because they
  are usually not open-market signals. Use when the user says "insider
  trades", "promoter buying", "what are promoters buying in RELIANCE",
  "SEBI insider trading disclosures", "PIT filings", "track promoter
  sales", or "run the insider tracker". The folder keeps its name,
  trader-pelosi, from the US edition; it tracks promoters now, not
  politicians.
argument-hint: "[symbol] [--person-category Promoters]"
---

# trader-pelosi

Promoters, directors, designated persons and key managerial personnel of
a listed company must tell the exchange, within two trading days, every
acquisition or disposal of shares above the threshold. NSE publishes
those disclosures on its insider-trading feed, and SAST Regulation 29
filings sit alongside for acquisitions and encumbrances past the
promoter thresholds. This skill reads both, notices the moment a new
disclosure appears, and flags anything in what you hold.

It is fast. It is not early. The disclosure is due within two trading
days of the trade, so by the time anyone reads it the trade is a day or
two old. There is no inside information here: only public filings, read
quickly. Say that every time.

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" --help
```

## What it reads and writes

- Reads `https://www.nseindia.com/api/corporates-pit?index=equities`
  (the PIT Regulation 7(2) disclosures: symbol, date, person category,
  person, mode, shares, value) and
  `https://www.nseindia.com/api/corporate-sast-reg29?index=equities`
  for SAST. The session warms its NSE cookies automatically.
- Writes `trader/state/pelosi.json` (the disclosure ids already shown, so
  each one alerts once).
- Reads `trader/portfolio.json` (if it exists) to flag disclosures in
  what you hold.

## The rules

- **Quote the exchange feed, not a tracker.** Every row comes from NSE's
  PIT feed with its symbol, date, category and mode. Third-party
  trackers are fine for browsing but can lag or garble; the exchange
  feed wins.
- **Amounts are exact.** The feed reports shares and rupee value
  precisely, not in ranges. Quote them exactly.
- **Category matters.** A Promoter Group purchase reads differently from
  a designated person's ESOP. The tool shows the category on every row.
- **Mode matters more.** Market Purchase and Market Sale are
  open-market trades; off-market transfers, ESOP allotments, gifts,
  pledges and revocations are disclosed too, and this tool hides them by
  default (`--all-modes` shows them). Pledges are often distress, not
  conviction: never read one as a buy.
- **Say the delay.** Disclosures land within two trading days of the
  trade, so a trade dated Monday may be read on Wednesday. Say it.

## Step 1: what has been disclosed

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --symbol RELIANCE
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --person-category Promoters
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --all-modes
```

`--symbol` repeats for more symbols; `--person-category` takes
Promoters, Promoter Group, Director, KMP, Designated Person and folds
plurals in.

## Step 2: watch for new ones

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" new --symbol RELIANCE
```

Shows only disclosures not seen at the last check (the first run shows
the last 45 days), and records them in the state file. Exit code 1 means
nothing new. Run it on a schedule during the week (`/loop 1h` or a
scheduled task); the feed updates intraday.

## Step 3: the SAST feed

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" sast
python3 "${CLAUDE_SKILL_DIR}/ptr.py parse saved-pit.json
```

`sast` lists Regulation 29 acquisitions and encumbrances. `parse` reads
a saved NSE PIT JSON response into clean rows.

## Example (from the bundled demo data)

```
NEW pit|TITAN|2026-10-15|Director|Rekha R Jhunjhunwala|Market Purchase|25000|85000000.
Rekha R Jhunjhunwala (Director), 25,000 bought shares of TITAN worth
Rs 8.50 cr (about Rs 3,400.00 a share), Market Purchase, on 2026-10-15
  <- TITAN is on your list
```

Then: "This is a public disclosure filed within two trading days of the
trade. It says what was bought in the open market, not why, and not
what anyone will buy next."

If the user wants to act on it, it goes the long way: shares only,
sized by `/trader-budget`, checked by `/trader-risk`, placed by
`/trader-broker` only after their yes.

## What it never does

- Never says or implies a promoter has inside information, or that
  copying promoters beats the market. No return claims.
- Never reads an off-market transfer, gift, ESOP or pledge as
  conviction buying or selling.
- Never places an order, and never automates any login.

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
- Promoter and insider trades are PUBLIC disclosures under SEBI PIT
  Regulation 7(2). This skill reads them fast; it has no inside
  information, and it says so.
