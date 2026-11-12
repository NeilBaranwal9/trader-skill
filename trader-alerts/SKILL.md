---
name: trader-alerts
description: >-
  Fetch delayed NSE/BSE quotes, check the NSE market clock, and manage price,
  percentage-move, and opening-bell alerts. Use for price checks, alert requests,
  or quote refreshes before portfolio sizing. Alerts do not place stop orders.
metadata:
  argument-hint: "[symbol] [price]"
---

# trader-alerts

Run `alerts.py` from this skill's actual absolute folder. Run it with the
user's project as the working directory so `trader/` state belongs to the
correct portfolio. Use `python` on Windows or `python3` where installed.

```text
python <skill-folder>/alerts.py clock
python <skill-folder>/alerts.py quote RELIANCE TCS --write
python <skill-folder>/alerts.py quote --holdings --write
python <skill-folder>/alerts.py add --symbol RELIANCE --above 2800
python <skill-folder>/alerts.py add --symbol TCS --stop 3800
python <skill-folder>/alerts.py add --symbol INFY --pct 3 --direction down
python <skill-folder>/alerts.py add --opening-bell
python <skill-folder>/alerts.py check
python <skill-folder>/alerts.py list
python <skill-folder>/alerts.py reset reliance-above-2800
```

Replace `<skill-folder>` with the resolved folder and quote paths containing
spaces. `quote --offline DIR`, `check --offline DIR`, and `--now ISO_TIME`
support reproducible examples without live requests.

## Workflow

1. Use the symbol, threshold, and direction the user supplied. Ask only for
   missing details. A stop alert reports a threshold crossing; it is not a
   protective broker order.
2. Add the rule and run one check. Show quote time and source, including fetch
   failures. A failed fetch is unknown, not evidence that the threshold missed.
3. For an ongoing alert request, use the host's scheduling tool if available.
   The command itself does not stay running. Confirm the actual schedule only
   after it has been created. Fifteen-minute polling is a reasonable default
   for delayed quotes, subject to the user's requested frequency.
4. If the user wants to trade, prepare sizing and risk checks, then a separate
   trader-broker ticket for their explicit yes.

## Files and rules

| File | Purpose |
| --- | --- |
| `trader/alerts.json` | Rules; see `alerts.example.json` |
| `trader/state/alerts.json` | Prior alerts, saved atomically |
| `trader/prices.json` | Merged prices and per-symbol source, quote time, fetch time, and circuit bands |

Thresholds must be finite and positive. Above/below/stop/target rules ring
once until reset; `rearm: true` enables rearming after crossing back.
Percentage rules compare to the previous close or an explicit `ref`, with
optional `direction: up/down`, and ring once per day. Missing previous close
is not replaced with today's opening price. Opening bell rings once per
trading day. Check exits 0 when something rings and 1 otherwise; inspect its
errors to distinguish a quiet check from failed data retrieval.

## Quote limitations

- Yahoo is unofficial and delayed. `--exchange NSE` uses `.NS`, BSE uses `.BO`.
  Use the correct provider instrument symbol; exchange suffix conversion is
  not an instrument-master lookup. Index aliases NIFTY/BANKNIFTY/SENSEX are
  supported for research, not equity order execution.
- NSE's warm cookie session provides circuit bands. `--source nse` cannot
  fetch BSE instruments. Respect provider failures; do not bypass blocking.
- Cached quotes retain individual timestamps. Refreshing one symbol does not
  refresh other entries. A corrupt cache is reported instead of silently erased.
- The broker's quote and order state determine actual execution. Delayed data
  is not suitable for triggering time-critical broker orders.

## NSE calendar

Regular hours are 09:15-15:30 IST, with pre-open 09:00-09:15. IST is UTC+05:30.
The bundled regular-session holidays cover 2026 and were checked against the
[NSE holiday feed](https://www.nseindia.com/api/holiday-master?type=trading)
on 2026-11-12. January 15 was the Maharashtra municipal election closure.
Outside the supported year the clock returns unknown/closed rather than
assuming weekdays are trading days. Special sessions, including Muhurat
trading, require the relevant exchange circular; they are not modeled.

## Order boundary

Education and tooling, not financial advice. This command never places,
changes, or cancels an order. Paper mode stays local. Any live broker action
requires trader-risk approval of the exact current ticket, explicit user yes,
and the host's broker-tool permission flow when available. Credentials belong
in the broker's secure configuration, never in chat or generated files.
