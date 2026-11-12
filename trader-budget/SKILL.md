---
name: trader-budget
description: Size proposed Indian equity purchases from target weights and an INR budget, keeping a cash buffer and enforcing whole shares, position caps, and order limits. Use for trade sizing or allocating investment money; use trader-rebalance for existing holdings.
metadata:
  argument-hint: "[budget in rupees]"
---

# Trader budget

Run `size.py` in this folder with Python, keeping the working directory at the user's trading project so `trader/` refers to their files. Resolve `<skill-dir>` to this folder's absolute path.

```bash
python "<skill-dir>/size.py" --budget 500000 --prices trader/prices.json --json
python "<skill-dir>/size.py" --weights RELIANCE=60,TCS=40 --prices trader/prices.json --write
```

## Inputs and output

- `trader/config.json`: use `config.example.json` as the schema. Obtain the budget from the user; preserve existing limits. Defaults: 10% cash, 25% maximum position, INR 500 minimum order and INR 200,000 maximum order. `max_order_inr: 0` disables that cap.
- `trader/targets.json`: weights as `{"weights": [{"ticker": "TCS", "weight": 40}]}` or a ticker-to-weight mapping. The bundled targets are illustrative fixtures, not verified current holdings.
- `trader/prices.json`: `{"prices": {"TCS": 4100}}`. Refresh prices with trader-alerts and report their timestamp. Missing, nonpositive or nonfinite prices cannot support sizing.
- `--write [PATH]` writes proposed orders, defaulting to `trader/orders.json`. It never submits them.

## Calculation and presentation

Drop blocked symbols, normalize the remaining weights, retain the cash buffer, and allocate under the smaller of the position cap and maximum order. Convert slices to whole shares, distribute affordable leftovers, and remove slices below the minimum. Show symbol, source weight, price, quantity, spend, effective cap, buffer and idle cash. A cap or expensive share can leave cash idle.

This is a new-purchase allocation, not a check of existing holdings or actual broker cash. For an existing portfolio use trader-rebalance. All proposals must pass trader-risk against current holdings and cash before trader-broker can request approval. A market-order estimate can change before execution; sizing does not guarantee a fill price.

The equity CLI supports CNC delivery on NSE/BSE. The Python helper's crypto mode uses approximate price-tier lot sizes for paper calculations only; exchange lot sizes and minimum notionals must come from the actual crypto venue before execution. Do not route crypto proposals to an equity broker.

These calculations and disclosures are not financial advice. Actual execution remains subject to trader-risk and the user's explicit yes for the concrete order in trader-broker.
