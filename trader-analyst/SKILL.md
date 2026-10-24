---
name: trader-analyst
description: >-
  The Earnings Analyst for India. Reads a company's reported Ind-AS
  quarterly numbers straight from NSE's results tape (revenue, OPM %,
  operating profit, net profit, EPS, audited or unaudited), falls back
  to Screener.in's consolidated quarters table when NSE has nothing,
  and sums up what changed: revenue, margins, net profit and EPS quarter
  by quarter, each against the same quarter a year earlier and the
  quarter before, with the trailing twelve months in INR. Writes a
  metrics file the screener reads. Use when the user says "how did
  Reliance's results look", "analyze the quarterly results", "what
  changed this quarter", "is revenue growing", "compare OPM margins",
  "run the analyst on my holdings", or names any NSE company with
  RELIANCE, TCS, HDFCBANK, INFY or ICICIBANK style symbols.
argument-hint: "[NSE symbols]"
---

# trader-analyst

Results season moves stocks, and the press release is written to put the
best number first. This skill reads the numbers the company actually
reported to the exchange, lines them up quarter by quarter, and says
plainly what changed.

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/facts.py" --help
```

## What it reads and writes

- Reads NSE's quarterly results tape
  (`https://www.nseindia.com/api/results-comparision?symbol=<SYMBOL>`):
  every quarter the company filed, revenue in rupees crore, reported
  OPM %, net profit and EPS. The NSE session warms its cookies
  automatically.
- When NSE has nothing for a symbol (young listings, sometimes
  mid-caps), it falls back to Screener.in's consolidated quarters table
  at `https://www.screener.in/company/<SYMBOL>/consolidated/`.
- Writes `trader/metrics.json` with `--metrics`: one row per company
  (TTM revenue, net income and EPS in INR, the latest OPM, net margin
  and growth) for `/trader-screener`. `metrics.example.json` in this
  folder is a real run for RELIANCE, TCS, INFY, HDFCBANK and ICICIBANK.

## The rules

- **Reported numbers first.** The table comes from what the company told
  the exchange. Use the results statement for context (guidance,
  segment colour) and say which numbers came from where.
- **Compare like with like.** Growth is against the same quarter a year
  earlier. Quarter-on-quarter changes are shown but many businesses are
  seasonal.
- **Respect the unaudited mark.** NSE marks quarters audited or
  unaudited; the tool marks unaudited quarters in the table. Say it.
- **OPM is reported, not computed.** When the company reports OPM %,
  that number is used as is. A blank is a blank, never a zero.
- **Flag one-offs.** When net profit is above operating profit, other
  income or tax items are inside it. The tool says so; read the results
  statement before calling it growth.

## Steps

1. Run it for the companies in question (or every ticker in
   `trader/targets.json`):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/facts.py" RELIANCE
   python3 "${CLAUDE_SKILL_DIR}/facts.py" RELIANCE TCS INFY --metrics trader/metrics.json
   ```

   `--quarters 8` shows two years, `--json` everything
   machine-readable.
2. Open the company's results statement when the numbers need context,
   and read it.
3. Write the summary: one line on the quarter (revenue, EPS, growth),
   one on margins, one on anything unusual (a one-off, an unaudited
   quarter), and the source. Plain words, real numbers, no adjectives
   the numbers do not support.

## Example (from the bundled demo run)

`facts.py RELIANCE`: quarter ending 2026-09-30 (Sep 2026), revenue
Rs 2,54,000 cr, +16.5% against a year earlier, net profit
Rs 20,500 cr (+16.5%), EPS Rs 15.10 (+16.2%), OPM 18.0%; last four
quarters Rs 9,94,100 cr revenue and Rs 56.30 EPS. Summary: "Revenue
grew 16.5% year on year with OPM at 18.0%, a quarter marked unaudited
on the NSE tape."

## What it never does

- Never says a stock is cheap, expensive, a buy or a sell. It reports
  what the company filed.
- Never invents a number the filings do not have, never turns a blank
  into a zero, never annualises a quarter to guess a year.
- Never hammers NSE: one warm session, a pause between calls.

## Safety

Education and tooling, not financial advice. This skill only reads
filings. Nothing places an order except `/trader-broker`, after
`/trader-risk` passes and the user types an explicit yes for that order.
