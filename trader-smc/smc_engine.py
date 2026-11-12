#!/usr/bin/env python3
"""Deterministic 11-Chapter Trading Master Playbook engine for trader-smc.

Implements a documented subset of playbook_rules_spec.json on one OHLCV
timeframe. Rule references explain intent; they are not proof of predictive
accuracy or complete coverage.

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

def _as_ist(timestamp):
    if timestamp is None:
        return None
    if isinstance(timestamp, str):
        try:
            timestamp = _dt.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise SMCEngineError("invalid ISO timestamp: %s" % timestamp) from exc
    if not isinstance(timestamp, _dt.datetime):
        raise SMCEngineError("timestamp must be a datetime or ISO datetime string")
    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    return timestamp.replace(tzinfo=ist) if timestamp.tzinfo is None else timestamp.astimezone(ist)


def validate_candles(candles):
    previous = None
    for i, c in enumerate(candles):
        try:
            o, h, l, close = [float(c[k]) for k in ("open", "high", "low", "close")]
        except (KeyError, TypeError, ValueError) as exc:
            raise SMCEngineError("Candle %d needs numeric OHLC values" % i) from exc
        if not all(math.isfinite(v) and v > 0 for v in (o, h, l, close)):
            raise SMCEngineError("Candle %d has non-positive or non-finite prices" % i)
        if h < max(o, close, l) or l > min(o, close, h):
            raise SMCEngineError("Candle %d has inconsistent OHLC bounds" % i)
        ts = _as_ist(c.get("timestamp"))
        if ts is not None and previous is not None and ts <= previous:
            raise SMCEngineError("Candle timestamps must be strictly increasing")
        if ts is not None:
            previous = ts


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
    """Map body-close breaks using only swings confirmed by the current bar.

    A radius-three pivot becomes available three bars after its location.
    Appending future bars cannot rewrite earlier events.
    """
    if not candles:
        return {"events": [], "trend": None, "idm_active": None, "idm_swept": False}
    start = 0 if start_index is None else start_index
    if not isinstance(start, int) or not 0 <= start < len(candles):
        raise SMCEngineError("start_index must identify an existing candle")
    events, trend, idm, idm_swept = [], None, None, False
    high = {"index": start, "price": candles[start]["high"], "type": "high"}
    low = {"index": start, "price": candles[start]["low"], "type": "low"}
    confirmed_high, confirmed_low = None, None
    radius = 3
    for i in range(start + 1, len(candles)):
        c = candles[i]
        j = i - radius
        if j >= start + radius:
            # Every value in this window is known by i; never inspect i + 1.
            window = candles[j - radius:i + 1]
            if all(candles[j]["high"] >= b["high"] for b in window):
                confirmed_high = {"index": j, "price": candles[j]["high"], "type": "high", "confirmed_index": i}
                if trend != "up":
                    high = confirmed_high
            if all(candles[j]["low"] <= b["low"] for b in window):
                confirmed_low = {"index": j, "price": candles[j]["low"], "type": "low", "confirmed_index": i}
                if trend != "down":
                    low = confirmed_low
        if idm is not None and not idm_swept:
            swept = c["low"] <= idm["price"] if idm["type"] == "low" else c["high"] >= idm["price"]
            if swept:
                idm_swept = True
                events.append({"type": "IDM_SWEPT", "index": i, "price": idm["price"], "idm": dict(idm)})
        direction = "up" if c["close"] > high["price"] else "down" if c["close"] < low["price"] else None
        if direction:
            level = high if direction == "up" else low
            event = {"type": "CHoCH" if trend and trend != direction else "BOS",
                     "index": i, "price": level["price"], "direction": direction}
            if event["type"] == "CHoCH":
                event.update(trend_before=trend, swing_side="left")
            else:
                event["level_type"] = "HH" if direction == "up" else "LL"
            events.append(event)
            trend = direction
            idm = confirmed_low if direction == "up" else confirmed_high
            idm_swept = False
            if direction == "up":
                high = {"index": i, "price": c["high"], "type": "high"}
            else:
                low = {"index": i, "price": c["low"], "type": "low"}
        else:
            if c["high"] > high["price"]:
                events.append({"type": "LIQUIDITY_SWEEP", "index": i, "price": high["price"], "direction": "high"})
            if c["low"] < low["price"]:
                events.append({"type": "LIQUIDITY_SWEEP", "index": i, "price": low["price"], "direction": "low"})
    return {"events": events, "trend": trend, "idm_active": idm, "idm_swept": idm_swept}

def _find_mapping_start(candles):
    """Use a fixed chronological origin; global extremes introduce lookahead."""
    return 0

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
    for j in range(current_i - radius, max(current_i - 50, radius - 1), -1):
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
    fvg_keys = {(f["start_idx"], f["type"]) for f in fvgs}

    for i in range(1, len(candles) - 1):
        c = candles[i]
        prev = candles[i - 1]

        # Uptrend OB: last selling candle with FVG above (CH04.R09)
        if trend in ("up", None):
            if c["close"] < c["open"]:  # selling candle (colour doesn't matter per CH04.R10)
                has_fvg_above = (i, "BISI") in fvg_keys
                if has_fvg_above:
                    ob = _build_ob(candles, i, "bullish", prev)
                    if ob:
                        obs.append(ob)

        # Downtrend OB: last buying candle with FVG below
        if trend in ("down", None):
            if c["close"] > c["open"]:
                has_fvg_below = (i, "SIBI") in fvg_keys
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
        min(obs, key=lambda b: b["distal"] if b["direction"] == "bullish" else -b["distal"])["is_extreme"] = True

    for ob in obs:
        ob["formed_index"] = ob["index"] + 2
        for j in range(ob["formed_index"] + 1, len(candles)):
            bar = candles[j]
            invalid = (bar["close"] < ob["distal"] if ob["direction"] == "bullish"
                       else bar["close"] > ob["distal"])
            touched = bar["low"] <= max(ob["proximal"], ob["distal"]) and bar["high"] >= min(ob["proximal"], ob["distal"])
            if invalid or (touched and j < len(candles) - 1):
                ob["mitigated"] = True
                ob["invalidated"] = invalid
                ob["mitigated_index"] = j
                break
    return obs


def _build_ob(candles, i, direction, prev_candle):
    """The distal edge is below a bullish zone and above a bearish zone."""
    c = candles[i]
    if direction == "bullish":
        wick = bool(prev_candle and c["low"] < prev_candle["low"])
        proximal = min(c["open"], c["close"]) if wick else max(c["open"], c["close"])
        distal = c["low"]
    else:
        wick = bool(prev_candle and c["high"] > prev_candle["high"])
        proximal = max(c["open"], c["close"]) if wick else min(c["open"], c["close"])
        distal = c["high"]
    return {"index": i, "direction": direction, "proximal": proximal,
            "distal": distal, "mt": (proximal + distal) / 2,
            "zone_type": "wick" if wick else "body", "mitigated": False}

def map_liquidity(candles, lookback_days=5):
    """CH05.R02-R03: Map external liquidity (PDH/PDL, swing highs/lows)
    and internal liquidity (EQH/EQL)."""
    if not candles:
        return {"external": [], "internal": [], "eqh": [], "eql": []}

    highs, lows = find_swings(candles, min_bars=3)
    external = []
    internal = []

    # PDH / PDL
    dated = [(i, c, _as_ist(c.get("timestamp"))) for i, c in enumerate(candles)]
    if dated[-1][2] is not None:
        today = dated[-1][2].date()
        prior_dates = [ts.date() for _, _, ts in dated if ts is not None and ts.date() < today]
        if prior_dates:
            previous = max(prior_dates)
            bars = [(i, c) for i, c, ts in dated if ts is not None and ts.date() == previous]
            external.append({"type": "PDH", "price": max(c["high"] for _, c in bars), "index": bars[-1][0], "swept": False})
            external.append({"type": "PDL", "price": min(c["low"] for _, c in bars), "index": bars[-1][0], "swept": False})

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
    for level in external + internal:
        after = candles[level.get("index", len(candles) - 2) + 1:]
        if level["type"] in ("PDH", "BSL", "EQH"):
            level["swept"] = any(c["high"] > level["price"] for c in after)
        if level["type"] in ("PDL", "SSL", "EQL"):
            level["swept"] = any(c["low"] < level["price"] for c in after)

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
            "ote": ote,
            "ote_sell": {level: range_low + level * (range_high - range_low) for level in OTE_LEVELS}}


# ---------------------------------------------------------------- Ch 10: Killzones & CBDR

def get_active_killzone(timestamp):
    """CH10.R04: Which IST killzone window is active right now?"""
    if isinstance(timestamp, _dt.datetime):
        timestamp = _as_ist(timestamp)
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
    dated = [_as_ist(c.get("timestamp")) for c in candles]
    current_day = dated[-1].date() if dated[-1] else None
    for c, ts in zip(candles, dated):
        if ts is not None and ts.date() == current_day:
            if open_time <= (ts.hour, ts.minute) < close_time:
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
    """Require a recent directional liquidity sweep, rebalance and later break."""
    trend = structure.get("trend")
    events = structure.get("events", [])
    recent = events[-10:]
    wanted_side = "low" if trend == "up" else "high"
    sweeps = [e for e in recent if (e["type"] == "IDM_SWEPT" and e.get("idm", {}).get("type") == wanted_side)
              or (e["type"] == "LIQUIDITY_SWEEP" and e.get("direction") == wanted_side)]
    # Preserve a recent completed sequence when another sweep follows it.
    sweep_index = sweeps[0]["index"] if sweeps else None
    breaks = [e for e in recent if e["type"] in ("BOS", "CHoCH") and e.get("direction") == trend
              and sweep_index is not None and e["index"] >= sweep_index]
    last_index = max((e["index"] for e in events), default=-1)
    rebalances = [f for f in fvgs if f.get("mitigated") and f.get("type") == ("BISI" if trend == "up" else "SIBI")
                  and sweep_index is not None and sweep_index <= f.get("mitigated_idx", -1) <= last_index]
    liquidity_taken, imbalance_rebalanced, mss_done = bool(sweeps), bool(rebalances), bool(breaks)
    return {"liquidity_taken": liquidity_taken, "imbalance_rebalanced": imbalance_rebalanced,
            "mss_done": mss_done, "all_three": liquidity_taken and imbalance_rebalanced and mss_done}


def detect_entry_models(candles, structure, fvgs, blocks, liquidity, dealing_range,
                        market="equity"):
    """Detect the implemented single-timeframe setup candidates.

    These are rule candidates, not calibrated success probabilities. M3
    requires a separate higher/lower-timeframe pipeline and is not emitted.
    """
    if not candles or structure.get("trend") not in ("up", "down"):
        return []
    models, last = [], candles[-1]
    trend, idm = structure["trend"], structure.get("idm_active")
    idm_swept = structure.get("idm_swept", False)
    latest_i = len(candles) - 1
    sweeps = [e for e in structure.get("events", []) if e["type"] == "IDM_SWEPT"]
    if idm and idm_swept and sweeps and sweeps[-1]["index"] == latest_i:
        models.append({"model": "M1_IDM_SWEEP", "trigger": "IDM swept on latest closed candle",
                       "probability": None, "idm_price": idm["price"]})
    desired = "bullish" if trend == "up" else "bearish"
    for flag, name in (("is_first", "M2_FIRST_OB"), ("is_extreme", "M4_EXTREME_OB")):
        ob = next((b for b in blocks if b.get(flag) and not b.get("mitigated")
                   and b.get("direction") == desired), None)
        if not ob or not idm_swept:
            continue
        bottom, top = sorted((ob["proximal"], ob["distal"]))
        touched = last["low"] <= top and last["high"] >= bottom
        respected = last["close"] >= bottom if desired == "bullish" else last["close"] <= top
        if touched and respected:
            confirmed = market != "crypto" or _has_ltf_bullish_displacement(candles, ob)
            if confirmed:
                models.append({"model": name, "trigger": "Latest closed candle retests an active block after IDM sweep",
                               "probability": None, "ob": ob, "ltf_confirmed": market == "crypto"})
    choch = [e for e in structure.get("events", []) if e["type"] == "CHoCH"]
    if choch and choch[-1]["index"] == latest_i:
        models.append({"model": "M5_CHOCH_SWEEP", "trigger": "Latest candle closes through the CHoCH level",
                       "probability": None, "choch_price": choch[-1]["price"]})
    return models

def _has_ltf_bullish_displacement(candles, ob, lookback=5):
    """Require a block tap followed by displacement in the supplied bars.

    This validates chronology on the supplied timeframe; it does not fetch
    an independent lower timeframe. Handles both bullish and bearish blocks.
    """
    recent = candles[-lookback:]
    bottom, top = sorted((ob["proximal"], ob["distal"]))
    bullish = ob.get("direction") == "bullish"
    tapped = False
    for i, c in enumerate(recent):
        tapped = tapped or c["low"] <= top and c["high"] >= bottom
        if tapped and i:
            if bullish and c["close"] > recent[i - 1]["high"] and c["close"] > c["open"]:
                return True
            if not bullish and c["close"] < recent[i - 1]["low"] and c["close"] < c["open"]:
                return True
    return False

def is_structural_choch_exit(candles, entry_trend="up"):
    """Require the latest closed bar to break a previously confirmed swing."""
    from trader_india_utils import get_closed_candles
    closed = get_closed_candles(candles)
    if len(closed) < 6:
        return False
    history = closed[:-1][-30:]
    highs, lows = find_swings(history, min_bars=2)
    if entry_trend in ("up", "buy", "long"):
        return bool(lows and closed[-1]["close"] < lows[-1]["price"])
    if entry_trend in ("down", "sell", "short"):
        return bool(highs and closed[-1]["close"] > highs[-1]["price"])
    raise SMCEngineError("entry_trend must be up or down")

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
    if market not in ("equity", "crypto"):
        raise SMCEngineError("market must be equity or crypto")
    if timestamps is not None:
        if len(timestamps) != len(candles):
            raise SMCEngineError("timestamps must match the candle count")
        candles = [dict(c, timestamp=ts) for c, ts in zip(candles, timestamps)]
    validate_candles(candles)
    candles = [dict(c, **{k: float(c[k]) for k in ("open", "high", "low", "close")}) for c in candles]
    if len(candles) < 10:
        raise SMCEngineError("Need at least 10 candles; got %d" % len(candles))

    # Historical arrays without timestamps are treated as completed offline bars.
    # Timed feeds and explicit completion flags are filtered consistently.
    live_candle = candles[-1]
    if all(c.get("timestamp") is not None for c in candles):
        from trader_india_utils import get_closed_candles
        structural_candles = get_closed_candles(candles)
    else:
        structural_candles = [c for c in candles if c.get("is_closed") is not False]
    if len(structural_candles) < 10:
        raise SMCEngineError("Need at least 10 closed candles")
    # Preserving original bars prevents mother-bar closes rewriting past events.
    merged = structural_candles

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
        stamp = _as_ist(structural_candles[-1].get("timestamp"))
        active_kz = get_active_crypto_killzone(stamp) if stamp is not None else None
    else:
        last_stamp = structural_candles[-1].get("timestamp")
        active_kz = get_active_killzone(last_stamp) if last_stamp is not None else None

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
        "closed_candle_count": len(structural_candles),
        "cbdr": cbdr,
        "limitations": ["Single timeframe rule candidates; M3 and calibrated success rates are unavailable."],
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
    """Read validated completed Yahoo bars; never analyze a still-forming bar."""
    import urllib.request as request
    from urllib.parse import urlencode, quote
    from trader_india_utils import get_closed_candles, interval_seconds
    seconds = interval_seconds(interval)
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?%s" % (quote(to_yf_ticker(symbol), safe=""), urlencode({"interval": interval, "range": period}))
    req = request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with request.urlopen(req, timeout=30) as response:
        data = json.load(response)
    chart = data.get("chart", {})
    if chart.get("error") or not chart.get("result"):
        raise SMCEngineError("Yahoo returned no candle data: %s" % chart.get("error"))
    result = chart["result"][0]
    timestamps = result.get("timestamp", [])
    quotes = result.get("indicators", {}).get("quote", [])
    if not quotes:
        raise SMCEngineError("Yahoo response has no quotes")
    q = quotes[0]
    out = []
    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    for i, value in enumerate(timestamps):
        values = [q.get(k, [])[i] if i < len(q.get(k, [])) else None for k in ("open", "high", "low", "close")]
        if any(v is None for v in values):
            continue
        stamp = _dt.datetime.fromtimestamp(value, ist)
        bar = dict(zip(("open", "high", "low", "close"), values))
        bar.update(timestamp=stamp, close_time=stamp + _dt.timedelta(seconds=seconds),
                   volume=(q.get("volume", [])[i] if i < len(q.get("volume", [])) else 0) or 0)
        out.append(bar)
    out = get_closed_candles(out, interval=interval)
    validate_candles(out)
    if not out:
        raise SMCEngineError("No complete valid candles available")
    return out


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
    lines.append("Killzone: %s" % (state["killzone"] or "none active"))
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
