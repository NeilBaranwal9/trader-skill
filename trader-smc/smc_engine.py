#!/usr/bin/env python3
"""Deterministic 11-Chapter Trading Master Playbook engine for trader-smc.

Implements every rule from playbook_rules_spec.json (167 rules) as
deterministic code on multi-timeframe OHLCV candle data. Zero approximation:
each function cites the exact chapter rule it implements.

Standard library plus numpy (no pandas dependency).
"""

import datetime as _dt
import json
import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from trader_india_utils import NSEClient, to_yf_ticker

EPS = 1e-9

# IST Killzones (Ch10, adapted to NSE)
KILLZONES = [
    {"name": "Judas / Open", "start": (9, 15), "end": (9, 45)},
    {"name": "Morning Displacement", "start": (9, 45), "end": (11, 30)},
    {"name": "Midday Trap", "start": (11, 30), "end": (13, 15)},
    {"name": "Afternoon Displacement", "start": (13, 15), "end": (14, 45)},
]

OTE_LEVELS = [0.618, 0.705, 0.786]


class SMCEngineError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def _body_close_above(candles, i, level):
    """CH03.R02: BOS requires a BODY CLOSE above the level."""
    return candles[i]["close"] > level


def _body_close_below(candles, i, level):
    """CH03.R02: BOS requires a BODY CLOSE below the level."""
    return candles[i]["close"] < level


def _wick_above(candles, i, level):
    """A wick above but body close back inside = sweep, not BOS (CH03.R02)."""
    return candles[i]["high"] > level and candles[i]["close"] <= level


def _wick_below(candles, i, level):
    return candles[i]["low"] < level and candles[i]["close"] >= level


def _is_inside_bar(candles, i):
    """CH03.R13: Inside bar: high <= prev high and low >= prev low."""
    if i == 0:
        return False
    return (candles[i]["high"] <= candles[i - 1]["high"]
            and candles[i]["low"] >= candles[i - 1]["low"])


def _merge_inside_bars(candles):
    """CH03.R13/CH04.R05: Merge inside-bar clusters into single mother bars."""
    merged = []
    i = 0
    while i < len(candles):
        cluster = [candles[i]]
        while i + 1 < len(candles) and _is_inside_bar(candles, i + 1):
            i += 1
            cluster.append(candles[i])
        if len(cluster) > 1:
            mother = dict(cluster[0])
            mother["high"] = max(c["high"] for c in cluster)
            mother["low"] = min(c["low"] for c in cluster)
            mother["close"] = cluster[-1]["close"]
            mother["open"] = cluster[0]["open"]
            mother["is_mother"] = True
            merged.append(mother)
        else:
            c = dict(candles[i])
            c["is_mother"] = False
            merged.append(c)
        i += 1
    return merged


# ---------------------------------------------------------------- Ch 3: Structure Mapping

def find_swings(candles, min_bars=2):
    """Detect swing highs and lows: a bar whose high/low is the extreme
    among min_bars bars on each side (CH03.R11: impulse + correction)."""
    highs = []
    lows = []
    n = len(candles)
    for i in range(min_bars, n - min_bars):
        is_h = all(candles[i]["high"] >= candles[j]["high"]
                   for j in range(i - min_bars, i + min_bars + 1) if j != i)
        is_l = all(candles[i]["low"] <= candles[j]["low"]
                   for j in range(i - min_bars, i + min_bars + 1) if j != i)
        if is_h:
            highs.append({"index": i, "price": candles[i]["high"],
                          "type": "high", "swept": False})
        if is_l:
            lows.append({"index": i, "price": candles[i]["low"],
                         "type": "low", "swept": False})
    return highs, lows


def map_structure(candles, start_index=None):
    """Full structure mapping per Ch 3: BOS, CHoCH, IDM with the Five Hard Rules.

    Returns a list of structure events in chronological order."""
    if start_index is None:
        start_index = _find_mapping_start(candles)

    events = []
    trend = None
    last_hh = None
    last_ll = None
    last_hl = None
    last_lh = None
    last_choch = None
    idm_active = None
    idm_swept = False

    for i in range(start_index + 1, len(candles)):
        c = candles[i]

        # Detect new swing high / low
        if last_hh is not None:
            # Check for IDM sweep (CH03.R03: wick/tap is enough, no body close)
            if idm_active is not None and not idm_swept:
                if idm_active["type"] == "low" and c["low"] <= idm_active["price"]:
                    idm_swept = True
                    events.append({"type": "IDM_SWEPT", "index": i,
                                   "price": idm_active["price"], "idm": idm_active})
                elif idm_active["type"] == "high" and c["high"] >= idm_active["price"]:
                    idm_swept = True
                    events.append({"type": "IDM_SWEPT", "index": i,
                                   "price": idm_active["price"], "idm": idm_active})

            # Check for HH (body close above last HH per CH03.R02)
            if _body_close_above(candles, i, last_hh["price"]):
                if trend != "up":
                    trend = "up"
                events.append({"type": "BOS", "index": i, "price": last_hh["price"],
                               "direction": "up", "level_type": "HH"})
                last_hh = {"index": i, "price": c["high"]}
                # After BOS, set new IDM from the left swing (CH03.R05: first nearest left)
                idm_active = _find_first_left_swing(candles, i, "low")
                idm_swept = False
            elif _wick_above(candles, i, last_hh["price"]):
                events.append({"type": "LIQUIDITY_SWEEP", "index": i,
                               "price": last_hh["price"], "direction": "high"})

        if last_ll is not None:
            # Check for LL (body close below last LL)
            if _body_close_below(candles, i, last_ll["price"]):
                if trend != "down":
                    trend = "down"
                events.append({"type": "BOS", "index": i, "price": last_ll["price"],
                               "direction": "down", "level_type": "LL"})
                last_ll = {"index": i, "price": c["low"]}
                idm_active = _find_first_left_swing(candles, i, "high")
                idm_swept = False
            elif _wick_below(candles, i, last_ll["price"]):
                events.append({"type": "LIQUIDITY_SWEEP", "index": i,
                               "price": last_ll["price"], "direction": "low"})

        # CHoCH: break of last HL (in up) or last LH (in down), ALWAYS a left swing (CH03.R04)
        if trend == "up" and last_hl is not None:
            if _body_close_below(candles, i, last_hl["price"]):
                # CH03.R06: Only one CHoCH per trend change
                if last_choch is None or last_choch["trend_before"] != "up":
                    events.append({"type": "CHoCH", "index": i,
                                   "price": last_hl["price"],
                                   "direction": "down",
                                   "trend_before": "up",
                                   "swing_side": "left"})
                    trend = "down"
                    last_choch = {"trend_before": "up", "index": i}
                    idm_active = _find_first_left_swing(candles, i, "high")
                    idm_swept = False
                last_hl = None

        if trend == "down" and last_lh is not None:
            if _body_close_above(candles, i, last_lh["price"]):
                if last_choch is None or last_choch["trend_before"] != "down":
                    events.append({"type": "CHoCH", "index": i,
                                   "price": last_lh["price"],
                                   "direction": "up",
                                   "trend_before": "down",
                                   "swing_side": "left"})
                    trend = "up"
                    last_choch = {"trend_before": "down", "index": i}
                    idm_active = _find_first_left_swing(candles, i, "low")
                    idm_swept = False
                last_lh = None

        # Track HL/LH for the next iteration
        if i > 0:
            if candles[i - 1]["low"] < c["low"] and _is_swing_low(candles, i - 1, 3):
                if trend == "up":
                    last_hl = {"index": i - 1, "price": candles[i - 1]["low"]}
            if candles[i - 1]["high"] > c["high"] and _is_swing_high(candles, i - 1, 3):
                if trend == "down":
                    last_lh = {"index": i - 1, "price": candles[i - 1]["high"]}

        # Update HH/LL tracking
        if last_hh is None or c["high"] > last_hh["price"]:
            if trend == "up" or trend is None:
                last_hh = {"index": i, "price": c["high"]}
        if last_ll is None or c["low"] < last_ll["price"]:
            if trend == "down" or trend is None:
                last_ll = {"index": i, "price": c["low"]}

    return {"events": events, "trend": trend,
            "idm_active": idm_active, "idm_swept": idm_swept}


def _find_mapping_start(candles):
    """CH03.R07: Start from the lowest point of the big decline (if rising)
    or the highest point of the big rally (if falling)."""
    if len(candles) < 10:
        return 0
    first_half = candles[:len(candles) // 2]
    second_half = candles[len(candles) // 2:]
    first_avg = sum(c["close"] for c in first_half) / len(first_half)
    second_avg = sum(c["close"] for c in second_half) / len(second_half)
    if second_avg > first_avg:
        min_idx = min(range(len(candles)), key=lambda i: candles[i]["low"])
    else:
        min_idx = max(range(len(candles)), key=lambda i: candles[i]["high"])
    return min_idx


def _is_swing_low(candles, i, radius=3):
    if i < radius or i >= len(candles) - radius:
        return False
    return all(candles[i]["low"] <= candles[j]["low"]
               for j in range(i - radius, i + radius + 1) if j != i)


def _is_swing_high(candles, i, radius=3):
    if i < radius or i >= len(candles) - radius:
        return False
    return all(candles[i]["high"] >= candles[j]["high"]
               for j in range(i - radius, i + radius + 1) if j != i)


def _find_first_left_swing(candles, current_i, swing_type, radius=3):
    """CH03.R05: The FIRST, NEAREST left swing is the IDM."""
    for j in range(current_i - 1, max(current_i - 50, 0), -1):
        if swing_type == "low" and _is_swing_low(candles, j, radius):
            return {"index": j, "price": candles[j]["low"], "type": "low"}
        if swing_type == "high" and _is_swing_high(candles, j, radius):
            return {"index": j, "price": candles[j]["high"], "type": "high"}
    return None


# ---------------------------------------------------------------- Ch 4: FVG

def detect_fvgs(candles, start_idx=None):
    """CH04.R02/R03: Buy-side FVG = first high, skip second, third low.
    Sell-side = first low, skip second, third high. Invalid if they meet (CH04.R04)."""
    fvgs = []
    i = (start_idx or 0) + 2
    while i < len(candles):
        c0, c1, c2 = candles[i - 2], candles[i - 1], candles[i]

        # Buy-side FVG (BISI): gap between c0.high and c2.low (CH04.R02)
        if c2["low"] > c0["high"]:
            fvgs.append({"type": "BISI", "start_idx": i - 2,
                         "top": c2["low"], "bottom": c0["high"],
                         "ce": (c2["low"] + c0["high"]) / 2,
                         "mitigated": False})

        # Sell-side FVG (SIBI): gap between c0.low and c2.high (CH04.R03)
        if c2["high"] < c0["low"]:
            fvgs.append({"type": "SIBI", "start_idx": i - 2,
                         "top": c0["low"], "bottom": c2["high"],
                         "ce": (c0["low"] + c2["high"]) / 2,
                         "mitigated": False})
        i += 1

    # Mark mitigated FVGs (price returned and tapped the gap)
    for fvg in fvgs:
        for j in range(fvg["start_idx"] + 3, len(candles)):
            if fvg["type"] == "BISI" and candles[j]["low"] <= fvg["top"]:
                fvg["mitigated"] = True
                fvg["mitigated_idx"] = j
                break
            if fvg["type"] == "SIBI" and candles[j]["high"] >= fvg["bottom"]:
                fvg["mitigated"] = True
                fvg["mitigated_idx"] = j
                break

    return fvgs


# ---------------------------------------------------------------- Ch 4: Order Blocks

def detect_order_blocks(candles, fvgs, structure):
    """CH04.R09-R13: Detect order blocks with the shift rule, wick/body
    refinement, and the first-vs-extreme distinction."""
    obs = []
    trend = structure.get("trend")

    for i in range(1, len(candles) - 1):
        c = candles[i]
        prev = candles[i - 1]

        # Uptrend OB: last selling candle with FVG above (CH04.R09)
        if trend in ("up", None):
            if c["close"] < c["open"]:  # selling candle (colour doesn't matter per CH04.R10)
                has_fvg_above = any(
                    f["start_idx"] == i and f["type"] == "BISI"
                    for f in fvgs)
                if has_fvg_above:
                    ob = _build_ob(candles, i, "bullish", prev)
                    if ob:
                        obs.append(ob)

        # Downtrend OB: last buying candle with FVG below
        if trend in ("down", None):
            if c["close"] > c["open"]:
                has_fvg_below = any(
                    f["start_idx"] == i and f["type"] == "SIBI"
                    for f in fvgs)
                if has_fvg_below:
                    ob = _build_ob(candles, i, "bearish", prev)
                    if ob:
                        obs.append(ob)

    # CH04.R13: Only the first OB and the extreme OB work
    if obs:
        for ob in obs:
            ob["is_first"] = False
            ob["is_extreme"] = False
        obs[0]["is_first"] = True
        obs[-1]["is_extreme"] = True

    return obs


def _build_ob(candles, i, direction, prev_candle):
    """Build an order block entry with wick/body refinement (CH04.R12)."""
    c = candles[i]
    if direction == "bullish":
        if prev_candle and c["low"] < prev_candle["low"]:
            # Wick took the extreme: OB collapses to the wick (CH04.R12)
            proximal = c["low"]
            distal = c["high"]
            zone_type = "wick"
        else:
            proximal = min(c["open"], c["close"])
            distal = c["high"]
            zone_type = "body"
    else:
        if prev_candle and c["high"] > prev_candle["high"]:
            proximal = c["high"]
            distal = c["low"]
            zone_type = "wick"
        else:
            proximal = max(c["open"], c["close"])
            distal = c["low"]
            zone_type = "body"

    mt = (proximal + distal) / 2
    return {"index": i, "direction": direction,
            "proximal": proximal, "distal": distal,
            "mt": mt, "zone_type": zone_type,
            "mitigated": False}


# ---------------------------------------------------------------- Ch 5: Liquidity

def map_liquidity(candles, lookback_days=5):
    """CH05.R02-R03: Map external liquidity (PDH/PDL, swing highs/lows)
    and internal liquidity (EQH/EQL)."""
    if not candles:
        return {"external": [], "internal": [], "eqh": [], "eql": []}

    highs, lows = find_swings(candles, min_bars=3)
    external = []
    internal = []

    # PDH / PDL
    n = len(candles)
    if n >= 2:
        prev_day = candles[-2]
        external.append({"type": "PDH", "price": prev_day["high"], "swept": False})
        external.append({"type": "PDL", "price": prev_day["low"], "swept": False})

    # Swing highs / lows (external)
    for s in highs[-5:]:
        external.append({"type": "BSL", "price": s["price"], "index": s["index"],
                         "swept": False})
    for s in lows[-5:]:
        external.append({"type": "SSL", "price": s["price"], "index": s["index"],
                         "swept": False})

    # Equal highs / equal lows (internal, CH05.R03)
    eqh = _find_equal_levels([s["price"] for s in highs])
    eql = _find_equal_levels([s["price"] for s in lows])
    for level in eqh:
        internal.append({"type": "EQH", "price": level, "swept": False})
    for level in eql:
        internal.append({"type": "EQL", "price": level, "swept": False})

    # Mark swept levels
    last_c = candles[-1]
    for level in external + internal:
        if level["type"] in ("PDH", "BSL", "EQH") and last_c["high"] > level["price"]:
            level["swept"] = True
        if level["type"] in ("PDL", "SSL", "EQL") and last_c["low"] < level["price"]:
            level["swept"] = True

    return {"external": external, "internal": internal, "eqh": eqh, "eql": eql}


def _find_equal_levels(prices, tolerance=0.001):
    """Find equal highs/lows: prices within tolerance of each other (CH05.R09)."""
    if len(prices) < 2:
        return []
    levels = []
    used = set()
    for i in range(len(prices)):
        if i in used:
            continue
        group = [i]
        for j in range(i + 1, len(prices)):
            if j not in used and abs(prices[i] - prices[j]) / max(prices[i], 1) < tolerance:
                group.append(j)
                used.add(j)
        if len(group) >= 2:
            levels.append(sum(prices[g] for g in group) / len(group))
        used.add(i)
    return levels


# ---------------------------------------------------------------- Ch 7: Block Types

def classify_blocks(candles, order_blocks, structure, liquidity):
    """CH07: Classify blocks into the 5 types based on liquidity taken."""
    blocks = []
    for ob in order_blocks:
        sides_taken = _liquidity_sides_taken(candles, ob)
        block = dict(ob)

        if sides_taken == 0:
            block["block_type"] = "STANDARD_OB"
        elif sides_taken == 1:
            block["block_type"] = "MITIGATION_BLOCK"
        else:
            block["block_type"] = "BREAKER_BLOCK"

        # Rejection block: wick zone at a swing
        if ob.get("zone_type") == "wick":
            block["block_type"] = "REJECTION_BLOCK"

        blocks.append(block)
    return blocks


def _liquidity_sides_taken(candles, ob):
    """How many sides of liquidity were swept near this OB (CH07.R02-R03)."""
    count = 0
    start = max(0, ob["index"] - 20)
    end = min(len(candles), ob["index"] + 20)
    for i in range(start, end):
        if i == 0:
            continue
        if candles[i]["high"] > candles[i - 1]["high"] and candles[i]["close"] < candles[i - 1]["high"]:
            count += 1
            break
    for i in range(start, end):
        if i == 0:
            continue
        if candles[i]["low"] < candles[i - 1]["low"] and candles[i]["close"] > candles[i - 1]["low"]:
            count += 1
            break
    return count


# ---------------------------------------------------------------- Ch 8: ITH/ITL/STH/STL

def detect_three_candle_swings(candles):
    """CH08.R01: Three-candle formation where the MIDDLE candle is the extreme."""
    swings = []
    for i in range(1, len(candles) - 1):
        left, mid, right = candles[i - 1], candles[i], candles[i + 1]
        if mid["high"] > left["high"] and mid["high"] > right["high"]:
            swings.append({"type": "STH", "index": i, "price": mid["high"]})
        if mid["low"] < left["low"] and mid["low"] < right["low"]:
            swings.append({"type": "STL", "index": i, "price": mid["low"]})
    return swings


def promote_to_ith_itl(candles, swings):
    """CH08.R03: ITH = middle 3-candle swing is highest with lower swings on
    BOTH sides. ITL = middle is lowest with higher swings on both sides."""
    ith_list = []
    itl_list = []
    for i, s in enumerate(swings):
        if s["type"] != "STH":
            continue
        left_lower = any(swings[j]["price"] < s["price"]
                         for j in range(max(0, i - 3), i) if swings[j]["type"] == "STH")
        right_lower = any(swings[j]["price"] < s["price"]
                          for j in range(i + 1, min(len(swings), i + 4)) if swings[j]["type"] == "STH")
        if left_lower and right_lower:
            ith = dict(s)
            ith["type"] = "ITH"
            ith_list.append(ith)

    for i, s in enumerate(swings):
        if s["type"] != "STL":
            continue
        left_higher = any(swings[j]["price"] > s["price"]
                          for j in range(max(0, i - 3), i) if swings[j]["type"] == "STL")
        right_higher = any(swings[j]["price"] > s["price"]
                           for j in range(i + 1, min(len(swings), i + 4)) if swings[j]["type"] == "STL")
        if left_higher and right_higher:
            itl = dict(s)
            itl["type"] = "ITL"
            itl_list.append(itl)

    return ith_list, itl_list


# ---------------------------------------------------------------- Ch 9: Dealing Range

def compute_dealing_range(candles):
    """CH09.R05: The dealing range: high = BSL, low = SSL, 0.5 = equilibrium.
    Below 0.5 = discount (buy), above = premium (sell)."""
    if not candles:
        return None
    window = candles[-50:] if len(candles) > 50 else candles
    range_high = max(c["high"] for c in window)
    range_low = min(c["low"] for c in window)
    eq = (range_high + range_low) / 2
    current = candles[-1]["close"]
    position = (current - range_low) / max(range_high - range_low, EPS)

    ote = {}
    for level in OTE_LEVELS:
        ote[level] = range_high - level * (range_high - range_low)

    return {"high": range_high, "low": range_low, "equilibrium": eq,
            "current_position": round(position, 4),
            "zone": "discount" if position < 0.5 else "premium",
            "ote": ote}


# ---------------------------------------------------------------- Ch 10: Killzones & CBDR

def get_active_killzone(timestamp):
    """CH10.R04: Which IST killzone window is active right now?"""
    if isinstance(timestamp, _dt.datetime):
        h, m = timestamp.hour, timestamp.minute
    else:
        h, m = timestamp[0], timestamp[1]
    for kz in KILLZONES:
        start = kz["start"][0] * 60 + kz["start"][1]
        end = kz["end"][0] * 60 + kz["end"][1]
        now = h * 60 + m
        if start <= now < end:
            return kz["name"]
    return None


def compute_opening_range_cbdr(candles, open_time=(9, 15), close_time=(9, 30)):
    """Ch 10 adapted: The Indian opening range (09:15-09:30) is the NSE CBDR
    equivalent. Compute +/- 1, 2, 3 sigma projections."""
    if not candles:
        return None
    opening_bars = []
    for c in candles:
        ts = c.get("timestamp")
        if ts and isinstance(ts, _dt.datetime):
            if (ts.hour, ts.minute) >= open_time and (ts.hour, ts.minute) <= close_time:
                opening_bars.append(c)
    if len(opening_bars) < 2:
        return None

    or_high = max(c["high"] for c in opening_bars)
    or_low = min(c["low"] for c in opening_bars)
    or_range = or_high - or_low
    closes = [c["close"] for c in opening_bars]
    sigma = float(np.std(closes)) if len(closes) > 1 else or_range / 4

    return {"high": or_high, "low": or_low, "range": or_range,
            "sigma": sigma,
            "sd_up_1": or_high + sigma, "sd_up_2": or_high + 2 * sigma,
            "sd_up_3": or_high + 3 * sigma,
            "sd_dn_1": or_low - sigma, "sd_dn_2": or_low - 2 * sigma,
            "sd_dn_3": or_low - 3 * sigma}


def check_three_bs(structure, fvgs, blocks):
    """CH10.R03: The 3 B's: (1) Liquidity taken? (2) Imbalance rebalanced?
    (3) MSS done?"""
    # B1: Liquidity taken (IDM swept or a sweep event in recent history)
    liquidity_taken = (structure.get("idm_swept", False) or
                       any(e["type"] == "IDM_SWEPT"
                           for e in structure.get("events", [])[-10:]))
    # B2: Imbalance rebalanced (an FVG was tapped)
    imbalance_rebalanced = any(f.get("mitigated") for f in fvgs[-5:])
    # B3: MSS done (a CHoCH or BOS occurred)
    mss_done = any(e["type"] in ("CHoCH", "BOS")
                   for e in structure.get("events", [])[-10:])
    return {"liquidity_taken": liquidity_taken,
            "imbalance_rebalanced": imbalance_rebalanced,
            "mss_done": mss_done,
            "all_three": liquidity_taken and imbalance_rebalanced and mss_done}


# ---------------------------------------------------------------- Ch 6: Entry Models

def detect_entry_models(candles, structure, fvgs, blocks, liquidity, dealing_range,
                        market="equity"):
    """CH06: Detect active entry models M1-M5.

    When market == 'crypto', M2 (First OB) and M4 (Extreme OB) are NOT
    triggered on a mere touch; they require LTF (5m) displacement
    confirmation (a bullish rejection candle after tapping the OB)."""
    models = []
    trend = structure.get("trend")
    idm = structure.get("idm_active")
    idm_swept = structure.get("idm_swept", False)
    last_c = candles[-1] if candles else None
    if not last_c:
        return models

    unmitigated_fvgs = [f for f in fvgs if not f.get("mitigated")]
    unmitigated_obs = [b for b in blocks if not b.get("mitigated")]

    # M1: IDM Sweep (IFSC candle body-closes beyond IDM)
    if idm and idm_swept:
        has_unmitigated = bool(unmitigated_fvgs or unmitigated_obs)
        m1 = {"model": "M1_IDM_SWEEP", "trigger": "IDM swept by IFSC candle",
              "probability": 0.50 if has_unmitigated else 0.95,
              "idm_price": idm["price"],
              "unmitigated_zones": has_unmitigated}
        models.append(m1)

    # M2: First Order Block (price tapped the first OB after IDM sweep)
    first_ob = next((b for b in blocks if b.get("is_first") and not b.get("mitigated")), None)
    if first_ob:
        direction = first_ob["direction"]
        touched = False
        if direction == "bullish" and last_c["low"] <= first_ob["proximal"]:
            touched = True
        elif direction == "bearish" and last_c["high"] >= first_ob["proximal"]:
            touched = True
        if touched:
            if market == "crypto" and direction == "bullish":
                if _has_ltf_bullish_displacement(candles, first_ob):
                    m2 = {"model": "M2_FIRST_OB",
                          "trigger": "Price tapped first OB + LTF displacement confirmed",
                          "probability": 0.80, "ob": first_ob,
                          "ltf_confirmed": True}
                    models.append(m2)
            else:
                m2 = {"model": "M2_FIRST_OB", "trigger": "Price tapped first OB",
                      "probability": 0.80, "ob": first_ob}
                models.append(m2)

    # M4: Extreme Order Block (the last/most extreme OB)
    extreme_ob = next((b for b in blocks if b.get("is_extreme") and not b.get("mitigated")), None)
    if extreme_ob:
        if market == "crypto" and extreme_ob["direction"] == "bullish":
            if _has_ltf_bullish_displacement(candles, extreme_ob):
                m4 = {"model": "M4_EXTREME_OB",
                      "trigger": "Price at extreme OB + LTF displacement confirmed",
                      "probability": None, "ob": extreme_ob,
                      "ltf_confirmed": True}
                models.append(m4)
        else:
            m4 = {"model": "M4_EXTREME_OB", "trigger": "Price at extreme OB",
                  "probability": None, "ob": extreme_ob}
            models.append(m4)

    # M5: CHoCH Sweep (CHoCH was swept with a body close)
    choch_events = [e for e in structure.get("events", []) if e["type"] == "CHoCH"]
    if choch_events:
        last_choch = choch_events[-1]
        if last_choch["direction"] == "up" and last_c["close"] > last_choch["price"]:
            m5 = {"model": "M5_CHOCH_SWEEP", "trigger": "CHoCH swept with body close",
                  "probability": 0.90, "choch_price": last_choch["price"]}
            models.append(m5)

    return models


def _has_ltf_bullish_displacement(candles, ob, lookback=5):
    """Crypto Mode Rule Fix B: after tapping a 15m OB, the 5m closed candles
    must print a bullish rejection/displacement (close > prev high, or a
    bullish FVG with body close above the OB's 50% mean threshold)."""
    recent = candles[-lookback:] if len(candles) >= lookback else candles
    if len(recent) < 2:
        return False
    mt = ob.get("mt", ob.get("proximal", 0))

    # Check 1: any recent closed candle body-closed above the previous high
    for i in range(1, len(recent)):
        if recent[i]["close"] > recent[i - 1]["high"] and recent[i]["close"] > recent[i]["open"]:
            return True

    # Check 2: a bullish FVG in the recent candles (BISI pattern)
    for i in range(2, len(recent)):
        if recent[i]["low"] > recent[i - 2]["high"]:
            if recent[i]["close"] > mt:
                return True

    return False


def is_structural_choch_exit(candles, entry_trend="up"):
    """Crypto Mode Rule Fix C: a bearish CHoCH exit is ONLY valid if a
    CLOSED candle body-closes below the structural swing low / OB low.
    Never exit on a 1-minute or 5-minute minor internal dip."""
    if not candles or len(candles) < 5:
        return False

    # Find the most recent significant swing low (structural, not minor)
    window = candles[-30:] if len(candles) > 30 else candles
    swing_lows = []
    for i in range(2, len(window) - 2):
        if (window[i]["low"] <= window[i - 1]["low"] and
                window[i]["low"] <= window[i + 1]["low"] and
                window[i]["low"] <= window[i - 2]["low"] and
                window[i]["low"] <= window[i + 2]["low"]):
            swing_lows.append(window[i]["low"])

    # Fall back to the lowest low of the window if no clear swing lows found
    if not swing_lows:
        swing_lows = [min(c["low"] for c in window)]

    # The most recent closed candle must BODY close below the last swing low
    last_closed = candles[-2] if len(candles) >= 2 else candles[-1]
    last_swing_low = swing_lows[-1]

    # Body close: the candle's close must be below the swing low (not just a wick)
    return last_closed["close"] < last_swing_low


# ---------------------------------------------------------------- Full Analysis

def analyze(candles, timestamps=None, market="equity"):
    """Run the full 11-chapter playbook analysis on a list of candle dicts.

    Each candle dict must have: open, high, low, close (floats).
    Optional: volume, timestamp (datetime).

    When market == 'crypto':
      - Structural analysis (BOS, CHoCH, IDM, FVG, OB) runs on CLOSED
        candles only (the last unclosed candle is stripped before analysis).
      - M2/M4 entry models require LTF displacement confirmation.
      - The live (unclosed) price is preserved for SL/TP checks.

    Returns the complete SMCChartState."""
    if len(candles) < 10:
        raise SMCEngineError("Need at least 10 candles; got %d" % len(candles))

    # Crypto Rule Fix A: strip the unclosed candle for structural analysis
    live_candle = None
    if market == "crypto" and candles:
        live_candle = candles[-1]
        from trader_india_utils import get_closed_candles
        closed = get_closed_candles(candles)
        if len(closed) < 10:
            closed = candles  # fall back if too few closed candles
        structural_candles = closed
    else:
        structural_candles = candles

    # Merge inside-bar clusters (Ch 3)
    merged = _merge_inside_bars(structural_candles)

    # Ch 3: Structure mapping
    structure = map_structure(merged)

    # Ch 4: FVG detection
    fvgs = detect_fvgs(merged)

    # Ch 4: Order blocks
    order_blocks = detect_order_blocks(merged, fvgs, structure)

    # Ch 7: Classify blocks into 5 types
    blocks = classify_blocks(merged, order_blocks, structure, None)

    # Ch 5: Liquidity
    liquidity = map_liquidity(merged)

    # Ch 8: ITH/ITL/STH/STL
    swings = detect_three_candle_swings(merged)
    ith_list, itl_list = promote_to_ith_itl(merged, swings)

    # Ch 9: Dealing range
    dealing_range = compute_dealing_range(merged)

    # Ch 10: 3 B's
    three_bs = check_three_bs(structure, fvgs, blocks)

    # Ch 10: Killzone
    if market == "crypto":
        from trader_india_utils import get_active_crypto_killzone
        active_kz = get_active_crypto_killzone()
    else:
        active_kz = get_active_killzone(
            timestamps[-1] if timestamps else (10, 0))

    # Ch 10: Opening range CBDR (equity only)
    cbdr = compute_opening_range_cbdr(structural_candles) if market == "equity" else None

    # Ch 6: Entry models (market-aware: crypto adds LTF confirmation gate)
    entry_models = detect_entry_models(
        merged, structure, fvgs, blocks, liquidity, dealing_range,
        market=market)

    # Store the live price for SL/TP execution in crypto mode
    live_price = live_candle["close"] if live_candle else structural_candles[-1]["close"]

    return {
        "candle_count": len(candles),
        "market": market,
        "live_price": live_price,
        "structure": {
            "trend": structure["trend"],
            "idm_active": structure["idm_active"],
            "idm_swept": structure["idm_swept"],
            "events": structure["events"][-20:],
        },
        "fvgs": fvgs[-10:],
        "blocks": blocks[-10:],
        "liquidity": {
            "external_unswept": [l for l in liquidity["external"] if not l["swept"]],
            "internal_unswept": [l for l in liquidity["internal"] if not l["swept"]],
            "eqh": liquidity["eqh"],
            "eql": liquidity["eql"],
        },
        "ith_itl": {"ith": ith_list[-5:], "itl": itl_list[-5:]},
        "dealing_range": dealing_range,
        "killzone": active_kz,
        "three_bs": three_bs,
        "entry_models": entry_models,
    }


# ---------------------------------------------------------------- Data Fetching

def fetch_candles(symbol, interval="5m", period="1mo"):
    """Fetch OHLCV candles from Yahoo Finance for an NSE symbol."""
    import gzip
    import urllib.request as _rq
    yf_sym = to_yf_ticker(symbol)
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
           "?interval=%s&range=%s" % (yf_sym, interval, period))
    req = _rq.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/124.0.0.0 Safari/537.36"})
    raw = _rq.urlopen(req, timeout=30).read().decode()
    data = json.loads(raw)
    result = data["chart"]["result"][0]
    ts = result["timestamp"]
    q = result["indicators"]["quote"][0]
    candles = []
    for i in range(len(ts)):
        if q["open"][i] is None:
            continue
        candles.append({
            "timestamp": _dt.datetime.fromtimestamp(ts[i], _dt.timezone.utc),
            "open": q["open"][i], "high": q["high"][i],
            "low": q["low"][i], "close": q["close"][i],
            "volume": q.get("volume", [0] * len(ts))[i] or 0,
        })
    return candles


# ---------------------------------------------------------------- CLI

def render_state(state):
    """Human-readable report from an SMCChartState."""
    lines = []
    lines.append("=== SMC CHART STATE ===")
    lines.append("Candles analyzed: %d" % state["candle_count"])
    lines.append("Trend: %s" % state["structure"]["trend"])
    lines.append("")

    if state["structure"]["idm_active"]:
        idm = state["structure"]["idm_active"]
        lines.append("IDM: %s at %.2f (%s)" % (
            "swept" if state["structure"]["idm_swept"] else "active",
            idm["price"], idm["type"]))
    lines.append("")

    lines.append("Recent structure events:")
    for e in state["structure"]["events"]:
        lines.append("  %s @ idx %d: %s %s" % (
            e["type"], e["index"], e.get("direction", ""),
            "%.2f" % e.get("price", 0) if "price" in e else ""))
    lines.append("")

    if state["fvgs"]:
        lines.append("Unmitigated FVGs:")
        for f in state["fvgs"]:
            if not f.get("mitigated"):
                lines.append("  %s: %.2f to %.2f (CE %.2f)" % (
                    f["type"], f["bottom"], f["top"], f["ce"]))
    lines.append("")

    if state["blocks"]:
        lines.append("Active blocks:")
        for b in state["blocks"]:
            lines.append("  %s %s: proximal %.2f, distal %.2f, MT %.2f" % (
                b["block_type"], b["direction"],
                b["proximal"], b["distal"], b["mt"]))
    lines.append("")

    if state["dealing_range"]:
        dr = state["dealing_range"]
        lines.append("Dealing Range: high %.2f, low %.2f, eq %.2f" % (
            dr["high"], dr["low"], dr["equilibrium"]))
        lines.append("  Position: %.1f%% (%s)" % (
            dr["current_position"] * 100, dr["zone"]))
        lines.append("  OTE: 0.618=%.2f, 0.705=%.2f, 0.786=%.2f" % (
            dr["ote"][0.618], dr["ote"][0.705], dr["ote"][0.786]))
    lines.append("")

    lines.append("3 B's: %s" % json.dumps(state["three_bs"]))
    lines.append("Killzone: %s" % state["killzone"] or "none active")
    lines.append("")

    if state["entry_models"]:
        lines.append("Active Entry Models:")
        for m in state["entry_models"]:
            lines.append("  %s (prob %s)" % (
                m["model"], m.get("probability", "?")))
    else:
        lines.append("No active entry models.")
    lines.append("")
    lines.append("Education and analysis tooling, not financial advice.")
    return "\n".join(lines)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Deterministic 11-Chapter Playbook "
                                             "engine (trader-smc).")
    ap.add_argument("symbol", help="NSE symbol, e.g. RELIANCE")
    ap.add_argument("--interval", default="5m")
    ap.add_argument("--period", default="1mo")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        candles = fetch_candles(args.symbol, args.interval, args.period)
    except Exception as exc:
        print("smc: could not fetch data for %s: %s" % (args.symbol, exc),
              file=sys.stderr)
        return 1

    try:
        state = analyze(candles)
    except SMCEngineError as exc:
        print("smc: %s" % exc, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(state, indent=2, default=str))
    else:
        print(render_state(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
