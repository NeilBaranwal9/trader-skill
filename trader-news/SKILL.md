---
name: trader-news
description: Read news and NSE corporate announcements for an Indian equity watchlist, tag relevant holdings, and report newly observed items. Use for stock news or announcement checks; ticker mentions alone do not request monitoring.
metadata:
  argument-hint: "[NSE symbols]"
---

# Trader news

Run this folder's `news.py` with Python. Resolve `<skill-dir>` to this directory and keep the working directory at the trading project.

```bash
python "<skill-dir>/news.py" --tickers RELIANCE TCS --hours 24 --json
python "<skill-dir>/news.py" --all --hours 72 --dry-run
```

## Inputs, sources and state

Watch symbols come from `--tickers`, then `trader/portfolio.json`, then `trader/targets.json`. Sources are Google News India RSS, NSE corporate announcements, Economic Times Markets and Moneycontrol. Source availability and feed coverage vary; show fetch errors rather than interpreting them as no news.

The NSE feed includes regulatory filings with different event-specific disclosure timelines. Do not describe every item as a same-day Regulation 30 event. Open the underlying filing to establish the applicable date, event and reporting regime.

`trader/state/news.json` remembers items actually shown for 30 days. `--all` shows seen items; `--dry-run` preserves state; `--no-announcements` restricts the check to headlines. A new check is one run. Ongoing monitoring or scheduling requires the user's request and the host's available scheduling mechanism.

## Accuracy and presentation

- Read the original story or filing before asserting an event. Headlines are leads; do not invent details behind an inaccessible/paywalled source.
- Preserve source timestamps and zones. A date-only announcement is explicitly marked `time unknown`; it is not assigned a fabricated publication time. Date-only items from the first calendar day of an hourly window can be included with that uncertainty.
- Distinct announcements sharing a generic title, such as Financial Result, remain distinct unless their IDs or links match. RSS IDs use full source identifiers.
- Show what touches the holdings, category/tags, date precision, source and link. Prefer exchange filings for what the company disclosed, and explain discrepancies with news reporting.

Exit 1 means no newly shown items; exit 2 means invalid input or an unrecoverable read error. Per-source failures appear in notes. A news item alone does not justify an order or predict a price move.
