---
name: trader-tax
description: Calculate FIFO Indian equity lot gains, sale tax estimates, and tax-loss harvesting proposals using recorded fiscal-year gains. Use for cost basis, holding periods, realized gains, planned sales or tax-loss harvesting.
metadata:
  argument-hint: "[NSE symbol]"
---

# Trader tax

Run this folder's `lots.py` with Python. Resolve `<skill-dir>` to this directory and keep the working directory at the trading project.

```bash
python "<skill-dir>/lots.py" report --lots
python "<skill-dir>/lots.py" sell TCS 10 --price 4100
python "<skill-dir>/lots.py" harvest --min-loss 1000 --write
python "<skill-dir>/lots.py" fy
```

## Records and scope

`trader/portfolio.json` holds cash and positions, each with dated lots (`id`, `date`, whole `shares`, total INR `cost`). Use broker records; never invent basis. Each portfolio file represents one demat account for FIFO. Duplicate IDs, duplicate positions, inconsistent totals and invalid numbers are rejected. Same-date lots retain their source order, so supply execution order where it affects matching.

`trader/prices.json` supplies current valuation prices; `trader/state/tax.json` contains recorded realized sales. `sell` simulates only. Use `sell --record` only for an actual fill not already recorded through trader-broker; it changes holdings and the realized log. Avoid two writers on the same portfolio/state files. Writes are individually atomic, but recording a sale is not a database transaction across files: reconcile against broker records after an interrupted write.

## NSE/BSE equity tax arithmetic

The encoded assumptions are Section 111A STCG at 20%, and Section 112A LTCG at 12.5% above INR 125,000. The estimates are base tax, excluding cess, surcharge, basic-exemption adjustments, other accounts and carried-forward losses. Confirm the applicable tax year and law before filing or acting; this is not tax advice.

Holding periods use calendar anniversaries: more than 12 months is long term; 12 months or less is short term. Same-day trades are shown separately as intraday/speculative and no slab-rate tax is estimated. Classification assumes the supplied records correctly distinguish delivery investment lots and trading activity. Special cases such as pre-2018 grandfathering, corporate-action basis adjustments and business-income classification require corrected source records or professional calculation.

Current-year short-term capital losses can offset long-term gains; long-term losses cannot offset short-term gains. A planned sale's tax is the change in estimated FY tax after adding it to recorded gains, not an independent use of the full annual exemption.

## Harvesting

FIFO can reach a newer loss only by consuming older lots first, including their gains. A positive conditional loss benefit is not a cash saving unless eligible taxable gains exist. The CLI evaluates against recorded FY gains and generates proposals only when verified incremental base-tax savings exceed estimated round-trip costs. It allocates the available gains across proposals so multiple candidates cannot claim the same offset twice.

The Python `harvest(..., realized=None)` API can show conditional illustrations, explicitly marked unverified; these cannot become orders. Record all relevant gains before using the estimate. Cess, surcharge, DP charges, slippage and unprovided brokerage may change the result. Friction includes delivery STT, exchange charges, buy stamp duty, provided brokerage on both sides and GST on brokerage/exchange charges.

India has no US-style 30-day wash-sale rule. The suggested rebuy date only skips weekends; check exchange holidays, actual settlement and broker holdings before using it. Do not promise deductibility or savings from a sale-and-repurchase scheme. `--write` outputs sell proposals to `trader/orders.json`; trader-risk and trader-broker still control any execution.

The optional crypto VDA helper is a simplified separate calculation. It does not determine transaction-specific deductions, TDS thresholds, other income or the final tax return.

These calculations and disclosures are not financial advice. Actual execution remains subject to trader-risk and the user's explicit yes for the concrete order in trader-broker.
