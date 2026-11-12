# PLAYBOOK REFERENCE: The 11-Chapter Trading Master Playbook

This is the companion source interpretation for `playbook_rules_spec.json`.
Chapter citations identify the course material, not implementation coverage or
statistically validated trading claims. The Python engine implements selected
heuristics; the TradingView file is a smaller structure/FVG research overlay.
Neither is a complete mechanical reproduction of the course. Any probabilities,
profit examples, or institutional-intent explanations below are source claims,
not measured outcomes of this software. See the repository audit notes for
implementation limitations and the automated checks for verified behavior.

Source: the complete 11-lecture SMC/ICT course by Guardeer, reconstructed from
the saved chapter files. All 11 chapters were read in full; nothing here is
from generic textbook SMC.

---

## 1. The Market Model (Chapter 1)

The market is a liquidity-transfer machine, not a pattern machine. Large
participants cannot fill size at an arbitrary price, so they engineer price
to where resting orders sit: above obvious highs, below obvious lows, and
behind retail stop-loss clusters.

- **POI**: a zone where institutional buying/selling is expected. HTF POI
  sets *where*; the 5m chart decides *when* (CH01.R09).
- **Sequencing at an HTF POI**: tap POI, form IDM, sweep IDM liquidity, tap
  OB/IMB, displacement rejection, entry (CH01.R10).
- Never enter on the first touch (CH01.R11). Wait for a BOS in the intended
  direction (CH01.R12). Displacement leaving an FVG is the institutional
  fingerprint (CH01.R18).
- **Invalidation**: a body close through a zone, never a wick (CH01.R13).
- Stops sit just beyond the zone extreme (observed 0.11 percent on Bank
  Nifty); targets are the next opposing liquidity pool; the geometry is
  15:1 to 20:1 R:R (CH01.R14, R15, R20).
- Support/resistance, trend lines, indicators and candlestick patterns are
  explicitly rejected (CH01.R16). "If you do not know where the liquidity
  is, you yourself are the liquidity" (CH01.R21).

## 2. Fractals (Chapter 2)

- Self-similar swing structure at every scale: HH/HL up, LH/LL down
  (CH02.R01, R02).
- The higher timeframe hides the tradeable detail. Shift Daily to 5m to 1m
  to expose the internal fractal and its CHoCH/IDM/BOS (CH02.R06).
- A minor pullback in a trending leg is a liquidity grab, not a reversal;
  its sweep is the entry cue (CH02.R03).
- Mark equal highs/lows as a liquidity band (CH02.R04).
- The POI (OB plus Imbalance) sits at the end of a leg (CH02.R05); entry is
  at the imbalance zone left by the break (CH02.R07).
- Stops are tiny and structural (0.10-0.34 percent observed); invalidation is
  a body close reclaiming the zone, never a wick (CH02.R08, R09).
- Targets are the next opposing fractal level on the HTF (2.48-4.26 percent
  observed), rolled forward with each BOS (CH02.R10, R11).
- The crowd's collective image is itself the liquidity (CH02.R12).

## 3. Structure Mapping: BOS, CHoCH, IDM (Chapter 3)

Structure mapping has exactly three components: BOS (continuation), CHoCH
(turning point) and IDM (the engineered bait).

**The Five Hard Rules:**

1. BOS/CHoCH require a **body close** beyond the level. A wick-only breach
   closing back inside is a BOS sweep (liquidity grab), not a BOS
   (CH03.R02).
2. IDM does **not** require a body close; a wick/tap is enough (CH03.R03).
3. CHoCH is always a **left swing**; a right-side swing is never a CHoCH
   (CH03.R04).
4. A higher high (or lower low) is confirmed by the IDM on its **left**
   side; the **first, nearest** left swing is the IDM, not the second or
   third farther swing (CH03.R05).
5. **One CHoCH per trend change**; subsequent breaks in the new trend are
   BOS. Exception: the double CHoCH when after the first CHoCH price breaks
   the next point without breaking the far point (CH03.R06).

**Where to start**: zoom the HTF fully out; start from the lowest point of
the most recent big decline (if rising) or the highest point of the most
recent big rally (if falling). Never from the middle (CH03.R07).

**Valid pullbacks (IDM filter)**: the inside bar's OWN low must be swept;
taking the low of a candle inside the inside bar means nothing; the cluster
counts as one candle (CH03.R13). The six invalid-pullback cases are listed
in the spec (CH03.R14).

A swing is an impulse plus a correction that grabs liquidity from the
previous candle (CH03.R11). Internal structure between an HH and its HL is
noise (CH03.R12). Treat an entire gap sequence as one candle (CH03.R10).

The 30m IDM sits slightly higher; the 5m IDM slightly lower: the finer
timeframe refines the IDM location (CH03.R17).

## 4. FVG, Order Block and Order Flow (Chapter 4)

- FVG is born only in **unhealthy** displacement (CH04.R01).
- **Buy-side FVG**: first candle's high, skip second, third candle's low
  (CH04.R02). **Sell-side**: first low, skip second, third high (CH04.R03).
- If the first high and third low meet, there is no FVG (CH04.R04).
- Inside-bar clusters count as one candle; a structure formed entirely
  inside an inside bar is not important (CH04.R05).
- Colour and size are irrelevant; all FVGs are equal in power (CH04.R06).
- FVGs live only between the IDM and the higher low / lower high. No FVG
  without an IDM (CH04.R07). Only the OB-coincident FVG works (CH04.R08).
- **OB**: the last selling candle with an FVG above (uptrend) / last buying
  candle with an FVG below (downtrend); colour does not matter, the maximum
  selling/buying point defines it (CH04.R09, R10).
- **OB shift rule**: if the candidate has no FVG in the required direction,
  shift to the next candle until one is found (CH04.R11).
- **Wick vs body**: wick-took-the-extreme OB collapses to the wick; a body
  OB uses the full body and its 50 percent (CH04.R12).
- Only the **first OB** (just above the IDM) and the **extreme OB** work;
  middle OBs give temporary momentum only (CH04.R13).
- **Order flow**: the last un-tapped selling pullback (uptrend) / buying
  pullback (downtrend); tapped zones are dead; a valid order flow always
  contains an OB and an FVG (CH04.R14, R15).
- Entry on the OB's FVG / the OB / the 50 percent of its body; SL beyond
  the OB extreme; refine the HTF OB into a nested LTF OB to shrink the stop
  (200 to 75 to 25 points observed); target the BOS or the swing beside it
  (CH04.R16-R19).

## 5. Liquidity (Chapter 5)

- Liquidity is the fuel of the market (CH05.R01).
- **External**: PDH, PDL, swing highs/lows (CH05.R02). **Internal**: equal
  highs/lows, trend lines, W/M patterns, triangles, wedges inside the range
  where 90 percent of retail gets trapped (CH05.R03).
- **Trend-dependent target table** (CH05.R04):
  - UP trend + PDL grabbed: full target = PDH.
  - UP trend + PDH grabbed: only a dip to the LTF POI, then resumes up.
  - DOWN trend + PDH grabbed: full target = PDL.
  - DOWN trend + PDL grabbed: only a bounce to the LTF POI, then resumes.
- **After BOS**: never buy the breakout; buy at the low's POI (uptrend) /
  sell at the high's POI (downtrend). Above the BOS sits the liquidity
  (CH05.R05).
- **After CHoCH**: never enter at the CHoCH; the counter-move comes FIRST
  (a long buying pullback after an up-CHoCH to the first left-side OB, or
  the selling dip after a down-CHoCH); the entry is at that POI (CH05.R06).
- **PDH/PDL twist**: when a previous-day level is grabbed for a reversal,
  the first left swing is a CHoCH, not an IDM (CH05.R07).
- Equal highs/lows are stacked liquidity targets (CH05.R09). A trend line
  works only 2 times in 10 (CH05.R10).
- Entry procedure after a grab: drop to the LTF, find the OB/FVG, enter on
  the tap (CH05.R11). Cap the target at the LTF POI when the grab is against
  the trend (CH05.R12).

## 6. POI and the Five Entry Models (Chapter 6)

- POI = Order Block + FVG + Order Flow (CH06.R01).
- **IFSC candle**: sweeps liquidity with a body close (CH06.R02).
- **Displacement**: an impulsive leg full of FVGs; the first sign of big
  players (CH06.R03). Three big candles with NO FVG/OB inside = trap leg;
  never enter (CH06.R04).
- **Engineering liquidity**: the swing just before the extreme POI; a
  deliberate trap (CH06.R05).
- Only **three places** to enter: first POI, one more, extreme POI. Never
  the middle (CH06.R06).
- HTF value is always greater; a whole HTF leg can be one LTF wick
  (CH06.R07). Fuel must match the target distance (CH06.R08).
- The confirmation sequence: external grab, buyer trap, seller trap,
  side-ways, displacement, retest, real move (CH06.R09).

**The Five Ranked Models (full trigger rules in the spec):**

| Model | Trigger | Probability |
| --- | --- | --- |
| M1 IDM Sweep | IFSC candle sweeps the IDM with a body close | 50% with unmitigated zones; 95-100% if none; 75-85% on a 30m IDM; 90% with LTF confirmation |
| M2 First OB | Body close past IDM the wrong way, then the next candle taps the first OB with a wick rejection | 80% minimum; 95-100% if no OB below |
| M3 HTF POI + LTF MSS | HTF POI rejection, then LTF MSS + LTF FVG tap | High (HTF + LTF confirmation) |
| M4 Extreme OB | First OB broken (it was the trap); use the extreme OB nearest the CHoCH | Use only at the extreme |
| M5 CHoCH Sweep | Extreme OB disrespected, the CHoCH is swept with a body close | 90% |

- SL beyond the POI extreme (HTF POI for HTF entries) (CH06.R11). Body close
  against the setup invalidates (CH06.R10). Target the HTF BOS / next HTF
  POI / opposing liquidity, preferably the FVG just below the HH
  (CH06.R12). Check the LTF displacement as confirmation for Daily/4H
  blocks (CH06.R13).

## 7. The Five Block Types and Premium/Discount (Chapter 7)

| Block | Definition | Key rule |
| --- | --- | --- |
| Advance OB | OB without an FVG; whole candle is the block | 50 percent MT is the working level |
| Mitigation Block | Swing fails to break the previous opposite swing; ONE side of liquidity only | One-colour candles: enter at the MT |
| Breaker Block | Takes BOTH sides of liquidity before tapping the OB | Needs a reason; SL above the breaker/last FVG |
| Rejection Block | The wick at a swing turning point | LTF needs 2+ wicks; HTF 1 strong wick; body close beyond 50 percent = trap (90 percent fail); no body close beyond 50 percent = works 99 percent |
| Reclaimed OB | MMBM/MMSM; blocks pre-placed on the LEFT side of a turn at a HTF POI | Up-to-down: take the swing HIGH's OB; down-to-up: the swing LOW's OB; requires MSS + displacement |

- **Mitigation vs breaker diagnostic**: the only difference is one side
  versus both sides of liquidity swept (CH07.R04).
- Every block requires a **higher-timeframe reason** (HTF POI/PI, a
  previous-day/week/month liquidity grab, or completed displacement);
  without it the block means nothing (CH07.R11).
- **MT invalidation**: a body close beyond a block's 50 percent against the
  trade invalidates it (CH07.R12).
- Premium/discount: Fib with only 0, 0.5, 1. Below 0.5 = discount (buy);
  above 0.5 = premium (sell); only when the bias agrees (CH07.R13, R14).
- Counter-trend entries carry small targets; with-trend entries large
  (CH07.R16). The LTF changes trend first, and it does so at the HTF POI
  (CH07.R18).

## 8. ITH, ITL, STH, STL (Chapter 8)

- **Three-candle formation**: the middle candle is the extreme, flanked by
  left and right candles (CH08.R01).
- STH/STL are the minor swings inside the ITH-ITL range (CH08.R02).
- **ITH**: middle three-candle swing highest, with lower swings on both
  sides; **ITL** the mirror (CH08.R03).
- Confirm the three-candle swings FIRST, then start the ITH/ITL map
  (CH08.R06).
- **Bias rule**: while bias is up, the ITL will NOT break; while bias is
  down, the ITH will NOT break. The three-candle swing breaks only when
  the bias flips (CH08.R04, R05).
- HTF gives direction, LTF gives the entry; taking direction from the LTF
  achieves nothing (CH08.R07). For the Indian market use the
  BOS/CHoCH/IDM mapping (CH08.R08).
- A **PD array** is an OB plus FVG; overlapping = double PD array = strong
  (CH08.R09).
- Stop beyond the last line of defence (the ITH/ITL is the first line of
  defence); an ITL break while bias is up means the bias changed
  (CH08.R10).
- Targets: the next ITH (up) / ITL (down) or the PD-array target
  (CH08.R11). No POI in the leg means price has no reason to go
  (CH08.R12).

## 9. Bias (Chapter 9)

- **ACTUAL BIAS = Time and Price Theory + Daily Bias + Dealing Range.** All
  three components together (CH09.R01).
- **OHLC pattern** (bearish): open, temporary high, expansion to the low,
  close near the low (CH09.R02). **OLHC pattern** (bullish): open,
  temporary low (fake), real momentum to the high, close near the high
  (CH09.R03).
- **Dealing Range**: high = BSL (buy-side liquidity), low = SSL (sell-side
  liquidity); the most important tool: it converts direction into specific
  liquidity targets (CH09.R05). Institutional levels: macro, intermediate
  term, daily short term (CH09.R06).
- **Mandatory sequence**: Monthly, Weekly, Daily, 15m, 5m. Never the
  reverse (CH09.R07). LTF entries only in the bias direction: "whenever a
  selling candle forms (bias up), look for the buy opportunity"
  (CH09.R08).
- Invalidation: pattern contradiction or the dealing-range extreme broken
  against the bias (CH09.R09). Targets: BSL for longs, SSL for shorts
  (CH09.R10).

## 10. Killzones, OTE, CBDR, Narrative and 3 B's (Chapter 10)

- Bias's second name is direction (CH10.R01). Narrative = the daily-chart
  story + the current range story (CH10.R02).
- **The 3 B's**: (1) Liquidity taken? (2) Imbalance rebalanced (FVG /
  volume imbalance / gap / OB / mitigation / void tapped)? (3) MSS done?
  All three align, the direction is resolved (CH10.R03).
- **Killzones**: trade inside the momentum windows, not all day (CH10.R04).
- **CBDR**: the pre-session range that predicts HOD/LOD. Smaller = more
  powerful (CH10.R06). Clone the range into 1st-4th standard divisions;
  price usually reaches SD1-SD2 (CH10.R07). Only in the bias direction;
  marking both directions is gambling (CH10.R08). The predicted HOD/LOD
  holds until the opposite extreme breaks (CH10.R09).
- **Asian range entry**: find the POI inside the range; if the Asian high
  is taken with displacement in the bias direction, look for the entry
  (CH10.R10).
- **OTE**: Fib levels 0.618, 0.705, 0.786; the 0.618-0.786 band is the
  golden pocket (CH10.R11). Mark the full clean leg (bottom-to-high for a
  buy, high-to-bottom for a sell); no big internal pullbacks (CH10.R12).
  Enter only with LTF confirmation (CH10.R13). No hurdle may sit between
  the entry and the target (CH10.R14). Targets are the opposing liquidity
  (CH10.R15). Do not trade every day (CH10.R16).

### NSE/IST Adaptations

The Chapter 10 session tools adapt to the Indian session (09:15-15:30 IST):

- **IST Killzones**: 09:15-09:45 Judas/Open, 09:45-11:30 Morning
  Displacement, 11:30-13:15 Midday Trap, 13:15-14:45 Afternoon
  Displacement.
- **Indian Opening Range** (09:15-09:30) is the NSE CBDR equivalent:
  measure the range, project +/-1, 2, 3 sigma for HOD/LOD manipulation
  zones; smaller range = more powerful; only in the bias direction.
- OTE golden pocket: 0.618, 0.705, 0.786.

## 11. The Grand Synthesis (Chapter 11)

- **The dependency chain**: Liquidity -> Market Structure -> Bias ->
  Fractal. No layer is possible without the one below (CH11.R01).
- The fractal is the market's actual algorithm; every other concept shows
  only probabilities because the fractal nature is missing (CH11.R02).
- Strategies work in their own place, not everywhere (CH11.R03).
- Bias needs a **destination** (the train and the station) (CH11.R04).
  Hints of a wrong bias: failed sweeps, wrong-side inducement, displacement
  against the read; the two-POI trap is where bias gets marked wrongly
  (CH11.R05).
- Structure is a **graveyard**: read the past to catch the present
  (CH11.R06).
- **Spark and explosion**: the LTF spark fires because the HTF has a
  formation to complete; the LTF is the fuse, the HTF is the payload
  (CH11.R07).
- Advanced liquidity: IDM is the bait, displacement is the evidence, the
  internal structure is where the trap runs, and large numbers
  (institutional size) are who gets trapped (CH11.R08).
- **Four questions every timeframe**: which liquidity swept? displacement
  followed? structure shifted? which POI pending and the destination?
  (CH11.R09). LTF and HTF agreeing = one fractal event at two scales;
  disagreeing = LTF noise inside an unfinished HTF step (CH11.R10).
- Never evaluate a setup in isolation; locate it inside the sequence first
  (CH11.R11). Ask why: which structure is being built, what does the
  market want, which timeframe drives, which spark lights the move
  (CH11.R12).

---

Education and analysis tooling, not financial advice.
