---
name: trader-news
description: >-
  The News Monitor for India. Watches breaking market news and exchange
  announcements for the stocks you hold (or are about to copy): Google
  News India headlines per symbol, Economic Times Markets and
  Moneycontrol market feeds, and every SEBI Regulation 30 announcement
  each company must file with NSE the same day (results, dividends,
  buybacks, board changes, credit ratings, SAST, legal). Shows only what
  is new since the last check, newest first, flags what touches your
  positions and why it matters, and never repeats an item. Use when the
  user says "any news on my stocks", "what is happening with Reliance",
  "monitor the news", "watch my portfolio", "did anything break",
  "check the announcements", "morning briefing", or names NSE symbols
  like RELIANCE, TCS, HDFCBANK, INFY, ICICIBANK.
argument-hint: "[NSE symbols]"
---

# trader-news

A position you hold can change in a minute: a results miss, a CEO
leaving, a SEBI order, a credit downgrade. This skill reads the feeds
that carry those first for each of your stocks and tells you only what
is new.

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/news.py" --help
```

## What it reads and writes

- Your symbols: `--tickers`, else `trader/portfolio.json` positions,
  else `trader/targets.json` weights (so it works right after
  `/trader-copycat`).
- Headlines: Google News India, one RSS search per symbol
  (`https://news.google.com/rss/search?q=<SYMBOL>+NSE+stock&hl=en-IN&gl=IN&ceid=IN:en`).
- Announcements: NSE's corporate announcements feed, which carries what
  SEBI Regulation 30 of the LODR Regulations makes every listed company
  tell the exchange the same day: financial results, dividends,
  buybacks, rights issues, acquisitions, board changes, credit ratings,
  insider trading and SAST filings. The NSE session warms its cookies
  automatically.
- Market-wide feeds, once per check: Economic Times Markets and
  Moneycontrol, with items tagged when they mention your symbols or
  company names.
- Writes `trader/state/news.json`: what has been shown (kept 30 days),
  so every item appears once.

## The rules

- **Headlines are leads, not facts.** Before telling the user something
  happened, open the story or the announcement and read it. Quote the
  source and link it. Never summarise a paywalled story you could not
  read: say it is paywalled.
- **Announcements beat headlines.** If a Regulation 30 filing and a
  headline disagree, the filing is what the company told the exchange.
  Items marked `!` carry important categories: Financial Result,
  Insider Trading / SAST, Credit Rating, Acquisition, Rights Issue,
  Resignation and more.
- **Say what it touches.** Every item lists the symbols it touches
  (the feed it came from plus any of your symbols or company names it
  mentions) and tags (earnings, analyst, legal, deal, capital, people,
  risk).
- **No predictions.** Report what was published. Never say what the
  stock will do next.

## Steps

1. Run the check:

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/news.py"
   python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers RELIANCE TCS HDFCBANK --hours 24
   ```

   Exit code 1 means nothing new. `--all` shows items already seen,
   `--no-announcements` runs headlines only, `--json` gives everything
   machine-readable, `--dry-run` leaves the state alone.
2. Read the items that matter: every `!` announcement, every item tagged
   earnings, legal or risk, and anything touching the biggest positions
   first.
3. Write a short brief: per symbol, what happened, the source and link,
   and one line on why it matters to this portfolio (its weight, from
   `trader/targets.json` or `trader/portfolio.json`).
4. If a story might change the plan (a credit downgrade, a delisting
   notice), say so and suggest `/trader-analyst` for the numbers or
   `/trader-risk` to recheck pending orders. Never act on a headline
   alone.

To run it on a schedule, use `/loop 30m /trader-news` during market
hours or a scheduled task each morning.

## Example (from the bundled demo data)

On RELIANCE and TCS, the 24-hour brief shows the NSE "Financial Result"
announcement for RELIANCE flagged `!` and tagged earnings, the ET
Markets wrap that names Reliance Industries rallying ahead of Q2
results, the Moneycontrol piece on TCS's European order win, and
Google News headlines for both. Brief: "RELIANCE (your biggest
position, 34.1%): board approved the September-quarter results today
(the exchange filing, marked important); TCS (23.97%): a multi-year
European deal win is the positive of the day. Nothing else touched your
five." When a symbol has no news, say so rather than padding the brief.

## What it never does

- Never invents or embellishes a story, a quote or a number.
- Never trades on news, and never tells the user to buy or sell because
  of a headline.
- Never hammers a server: one request per feed per symbol, a pause
  between calls.

## Safety

Education and tooling, not financial advice. This skill only reads and
reports. Nothing places an order except `/trader-broker`, after
`/trader-risk` passes and the user types an explicit yes for that order.
