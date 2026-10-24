---
name: trader-brain
description: >-
  The Unified Intelligence Packet and Decision Brain. Assembles every
  skill in the pack into a single actionable recommendation when you ask
  "Analyze RELIANCE", "Should I buy INFY?", "What does Kronos say on
  BANKNIFTY?", or "How did the self-tester do?". Combines the SMC
  Playbook Engine's structure analysis (BOS/CHoCH/IDM, FVG, blocks,
  liquidity, dealing range, 3 B's, entry models M1-M5) with the
  reverse-engineered Kronos-2K Monte Carlo forecast (win_prob_tp1,
  stop_hunt_prob, displacement_prob), the institutional footprint
  (trader-copycat bulk deals, trader-pelosi SEBI PIT insider trades,
  trader-news Reg 30 announcements), and the live self-test track record
  from trader-orchestrator. Produces an exact INR execution blueprint:
  BUY_LIMIT or SELL_LIMIT or WAIT, entry price refined to the OTE 0.705
  level, hard distal stop-loss, TP1 internal liquidity, TP2 external
  liquidity, trailing ITH/ITL stop, integer share quantity for your
  budget, net post-STT risk-to-reward, and a ready-to-confirm broker
  payload. Never places an order itself. Not financial advice.
argument-hint: "[inspect] [symbol] [--budget 500000]"
---

# trader-brain

The Decision Brain is the skill YOU talk to in natural language. When
you say "Analyze RELIANCE" or "Should I buy INFY right now?", this is
the tool that assembles the complete picture from every other skill in
the pack and produces one clear recommendation with exact prices.

`${SKILL_DIR}` below is this skill's folder.

```bash
python "${SKILL_DIR}/brain_cli.py" inspect RELIANCE
python "${SKILL_DIR}/brain_cli.py" inspect RELIANCE --budget 500000
python "${SKILL_DIR}/brain_cli.py" inspect BANKNIFTY --no-kronos
python "${SKILL_DIR}/brain_cli.py" selftest
```

## What it assembles

| layer | skill | what it contributes |
| --- | --- | --- |
| Structure | trader-smc | Trend, BOS/CHoCH/IDM, FVG, blocks, liquidity, dealing range, 3 B's, entry models M1-M5 |
| Forecast | trader-kronos | 2048-context Monte Carlo: win_prob_tp1, win_prob_tp2, stop_hunt_prob, displacement_prob |
| Institutional | trader-copycat | NSE bulk/block deal accumulation by superstar |
| Institutional | trader-pelosi | SEBI PIT Reg 7(2) promoter/insider trades |
| Institutional | trader-news | SEBI Reg 30 corporate announcements |
| Track record | trader-orchestrator | Live self-test win rate for this exact setup |
| Execution | trader-budget + trader-tax + trader-risk | Integer share quantity, post-tax R:R, ready broker payload |

## The decision logic (grounded in the Playbook)

The recommendation follows the Ch 11 dependency chain
(Ch 11 CH11.R01): Liquidity -> Structure -> Bias -> Fractal.

1. **Trend first** (Ch 9). No trend = AVOID.
2. **3 B's checklist** (Ch 10). Liquidity taken? Imbalance rebalanced?
   MSS done? If incomplete, WAIT.
3. **IDM status** (Ch 3/6). IDM active but not swept = WAIT_FOR_IDM_SWEEP.
4. **Entry model** (Ch 6). M1-M5 triggered? If none, WAIT_FOR_LTF_MSS.
5. **Premium/Discount** (Ch 7). Buy only in discount, sell only in
   premium, when the bias agrees.
6. **Kronos confirmation**. win_prob_tp1 below 40 percent = downgrade to
   WAIT. stop_hunt_prob above 50 percent = warn about the sweep.
7. **Self-test calibration**. Historical win rate below 30 percent on
   this exact setup = caution flag.

## Output: the execution blueprint

When the recommendation is BUY_LIMIT or SELL_LIMIT, the packet includes:
- Exact entry price (refined to the OTE 0.705 level per Ch 10)
- Hard distal stop-loss
- TP1 (internal liquidity) and TP2 (external liquidity)
- Trailing ITH/ITL stop (Ch 8 first line of defence)
- Integer share quantity for your budget (whole shares only, NSE/BSE)
- Net post-STT/post-tax risk-to-reward
- A ready-to-confirm broker payload (trader-broker format)

## Safety

- Education and tooling, not financial advice. This is a decision
  engine, not a crystal ball.
- This skill NEVER places an order. The broker payload it produces goes
  to /trader-risk for checking and /trader-broker for your explicit yes
  through the two-gate confirmation.
- No options, intraday leverage, derivatives, short selling or margin
  unless the config allows it and the user confirms.
- Broker keys live in environment variables, never in the chat.
