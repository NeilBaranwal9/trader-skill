#!/usr/bin/env python3
"""Kronos Monte Carlo research forecasts in the input price units.

The default context is the 512-bar training length. Longer contexts use
experimental rotary frequency scaling and overlapping tokenization; they
have not been validated for predictive accuracy. No attention-temperature
compensation is applied. Historical timestamps must be actual completed
bars. Every target frequency is conditional on a filled entry.
"""

import datetime as _dt
import json
import hashlib
import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_KRONOS_VENDOR = os.path.join(_HERE, "vendor", "kronos")
if os.path.isdir(_KRONOS_VENDOR) and _KRONOS_VENDOR not in sys.path:
    sys.path.insert(0, _KRONOS_VENDOR)

from trader_india_utils import NSEClient, to_yf_ticker

try:
    import torch
    import torch.nn.functional as F
    HAS_TORCH = True
except ImportError:
    HAS_TORCH = False

DEFAULT_MAX_CONTEXT = 512
TRAIN_CONTEXT = 512
PRICE_COLS = ["open", "high", "low", "close"]
VOL_COL = "volume"
AMT_COL = "amount"
CLIP = 5.0


class KronosExtendedError(Exception):
    pass


# ---------------------------------------------------------------- timestamps

NSE_HOLIDAYS_2026 = {
    "2026-01-15", "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26",
    "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24",
    "2026-12-25",
}


def is_nse_trading_day(d):
    if d.year != 2026:
        raise KronosExtendedError("NSE holiday calendar only covers 2026; provide a verified calendar for %d" % d.year)
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in NSE_HOLIDAYS_2026


def next_trading_time(ts, freq_minutes=5):
    """Next NSE bar opening on a grid anchored at 09:15 IST; close is excluded."""
    if not isinstance(freq_minutes, int) or isinstance(freq_minutes, bool) or not 1 <= freq_minutes <= 375:
        raise KronosExtendedError("freq_minutes must be an integer from 1 through 375")
    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    aware = ts.tzinfo is not None
    local = ts.astimezone(ist) if aware else ts.replace(tzinfo=ist)
    for _ in range(370):
        d = local.date()
        opening = _dt.datetime.combine(d, _dt.time(9, 15), tzinfo=ist)
        close = _dt.datetime.combine(d, _dt.time(15, 30), tzinfo=ist)
        if is_nse_trading_day(d):
            steps = max(0, math.floor((local - opening).total_seconds() / (60 * freq_minutes)) + 1)
            candidate = opening + _dt.timedelta(minutes=steps * freq_minutes)
            if candidate < close:
                return candidate if aware else candidate.replace(tzinfo=None)
        local = _dt.datetime.combine(d + _dt.timedelta(days=1), _dt.time(0), tzinfo=ist)
    raise KronosExtendedError("Could not find a trading session within one year")

def generate_nse_future_timestamps(last_ts, pred_len, freq_minutes=5):
    """pred_len future NSE bar timestamps, strictly inside 09:15-15:30 IST
    on valid trading days, skipping weekends and all NSE holidays."""
    if not isinstance(pred_len, int) or isinstance(pred_len, bool) or pred_len < 1:
        raise KronosExtendedError("pred_len must be a positive integer")
    out = []
    ts = last_ts
    for _ in range(pred_len):
        ts = next_trading_time(ts, freq_minutes)
        out.append(ts)
    return out


def calc_time_stamps(timestamps):
    """Kronos temporal features: minute, hour, weekday, day, month."""
    return np.array([[t.minute, t.hour, t.weekday(), t.day, t.month]
                     for t in timestamps], dtype=np.float32)


# ---------------------------------------------------------------- patch 1: RoPE

def compute_ntk_rope_params(target_context, train_context=TRAIN_CONTEXT, dim=52):
    """NTK-aware RoPE scaling: the rotary base theta is scaled so that the
    effective frequency range covers target_context positions without the
    catastrophic degradation of naive extrapolation.

    theta' = theta * alpha^(d / (d - 2)) where alpha = target / train.
    The second return value is the theoretical m = 0.1 * ln(alpha) + 1.0
    factor sometimes proposed for long contexts. It is diagnostic only:
    apply_rope_scaling does not apply temperature compensation and reports 1.0.

    Returns (scaled_base, theoretical_attention_temperature)."""
    if target_context <= 0 or train_context <= 0 or dim <= 2:
        raise KronosExtendedError("contexts must be positive and rotary dim must exceed two")
    alpha = float(target_context) / float(train_context)
    if alpha <= 1.0:
        return 10000.0, 1.0
    scaled_base = 10000.0 * (alpha ** (dim / (dim - 2)))
    attn_temp = 0.1 * math.log(alpha) + 1.0
    return scaled_base, attn_temp


def apply_rope_scaling(model, target_context, train_context=TRAIN_CONTEXT):
    """Experimental RoPE frequency scaling. Attention temperature stays 1.0."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for RoPE scaling")
    ropes = [block.self_attn.rotary for block in model.transformer]
    if hasattr(model, "dep_layer") and hasattr(model.dep_layer, "cross_attn"):
        ropes.append(model.dep_layer.cross_attn.rotary)
    scaled_base = 10000.0
    for rope in ropes:
        head_dim = rope.inv_freq.shape[0] * 2
        scaled_base, _ = compute_ntk_rope_params(target_context, train_context, head_dim)
        rope.inv_freq = 1.0 / (scaled_base ** (torch.arange(0, head_dim, 2,
            dtype=torch.float32, device=rope.inv_freq.device) / head_dim))
        rope.seq_len_cached = None
    return scaled_base, 1.0

def rolling_window_encode(tokenizer, data, window=TRAIN_CONTEXT, stride=256):
    """Encode windows with one shared normalization and exact overlap trimming."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for tokenization")
    data = np.asarray(data, dtype=np.float32)
    if data.ndim != 2 or data.shape[0] == 0 or data.shape[1] != 6 or not np.isfinite(data).all():
        raise KronosExtendedError("tokenizer input must be a finite, nonempty [T, 6] array")
    if not isinstance(window, int) or not isinstance(stride, int) or not 0 < stride <= window:
        raise KronosExtendedError("require 0 < stride <= window")
    n = len(data)
    mean, std = data.mean(axis=0), data.std(axis=0) + 1e-5
    normalized = np.clip((data - mean) / std, -CLIP, CLIP)
    starts = list(range(0, max(n - window, 0) + 1, stride))
    if starts[-1] != max(n - window, 0):
        starts.append(max(n - window, 0))
    try:
        device = next(tokenizer.parameters()).device
    except (AttributeError, StopIteration):
        device = "cpu"
    streams, covered = [[], []], 0
    with torch.inference_mode():
        for start in starts:
            end = min(start + window, n)
            ids = tokenizer.encode(torch.from_numpy(normalized[start:end][None]).to(device), half=True)
            overlap = max(0, covered - start)
            for stream, token_ids in zip(streams, ids):
                stream.append(token_ids[:, overlap:])
            covered = end
    return torch.cat(streams[0], dim=1), torch.cat(streams[1], dim=1), mean, std

def windowed_decode(tokenizer, s1_ids, s2_ids, mean, std, window=TRAIN_CONTEXT):
    """Decode (s1, s2) token tensors back to [T, 6] price arrays using the
    supplied terminal-window normalization statistics."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for decoding")
    with torch.inference_mode():
        z = tokenizer.decode([s1_ids, s2_ids], half=True)
        arr = z.squeeze(0).cpu().numpy()
    return arr * std + mean


# ---------------------------------------------------------------- patch 3: Monte Carlo

def monte_carlo_trajectories(model, tokenizer, s1_ids, s2_ids, x_stamp, y_stamp,
                              pred_len=24, num_samples=30, temperature=0.85,
                              top_p=0.90, max_context=DEFAULT_MAX_CONTEXT):
    """Generate M independent future K-line trajectories by sampling from the
    dual (s1, s2) heads autoregressively.

    Returns normalized predictions of shape [M, pred_len, 6]."""
    if not HAS_TORCH:
        raise KronosExtendedError("torch is required for Monte Carlo")
    model.eval()
    if any(not isinstance(v, int) or isinstance(v, bool) for v in (pred_len, num_samples, max_context)):
        raise KronosExtendedError("prediction length, samples and context must be integers")
    if pred_len < 1 or pred_len > TRAIN_CONTEXT or num_samples < 1 or max_context < 1:
        raise KronosExtendedError("invalid prediction length, sample count or context")
    if not math.isfinite(temperature) or temperature <= 0 or not 0 < top_p <= 1:
        raise KronosExtendedError("temperature must be positive and 0 < top_p <= 1")
    if s1_ids.ndim != 2 or s1_ids.shape[0] != 1 or s1_ids.shape[1] == 0 or s2_ids.shape != s1_ids.shape:
        raise KronosExtendedError("token streams must have matching nonempty [1, length] shapes")
    if x_stamp.shape[1] != s1_ids.shape[1] or y_stamp.shape[1] != pred_len:
        raise KronosExtendedError("token and timestamp lengths must match")
    with torch.inference_mode():
        batch_s1 = s1_ids.repeat(num_samples, 1)
        batch_s2 = s2_ids.repeat(num_samples, 1)
        batch_xstamp = x_stamp.repeat(num_samples, 1, 1)
        batch_ystamp = y_stamp.repeat(num_samples, 1, 1)

        full_stamp = torch.cat([batch_xstamp, batch_ystamp], dim=1)
        total_len = s1_ids.shape[1] + pred_len

        gen_s1 = torch.zeros(num_samples, pred_len, dtype=s1_ids.dtype, device=s1_ids.device)
        gen_s2 = torch.zeros(num_samples, pred_len, dtype=s2_ids.dtype, device=s2_ids.device)

        ctx_s1 = batch_s1[:, -max_context:].clone()
        ctx_s2 = batch_s2[:, -max_context:].clone()
        ctx_len = ctx_s1.shape[1]

        for i in range(pred_len):
            context_end = s1_ids.shape[1] + i
            cur_stamp = full_stamp[:, max(0, context_end - max_context):context_end, :].contiguous()
            if ctx_len + i <= max_context:
                in_s1 = ctx_s1[:, :ctx_len + i] if i > 0 else ctx_s1
                in_s2 = ctx_s2[:, :ctx_len + i] if i > 0 else ctx_s2
            else:
                in_s1 = ctx_s1
                in_s2 = ctx_s2

            s1_logits, context = model.decode_s1(in_s1, in_s2, cur_stamp)
            s1_logits = s1_logits[:, -1, :]
            s1_logits = s1_logits / temperature
            sorted_logits, sorted_idx = torch.sort(s1_logits, descending=True, dim=-1)
            cum_probs = torch.cumsum(F.softmax(sorted_logits, dim=-1), dim=-1)
            sorted_remove = cum_probs > top_p
            sorted_remove[..., 1:] = sorted_remove[..., :-1].clone()
            sorted_remove[..., 0] = False
            indices_to_remove = sorted_remove.scatter(1, sorted_idx, sorted_remove)
            s1_logits[indices_to_remove] = -float("inf")
            s1_probs = F.softmax(s1_logits, dim=-1)
            sample_s1 = torch.multinomial(s1_probs, 1)

            s2_logits = model.decode_s2(context, sample_s1)
            s2_logits = s2_logits[:, -1, :]
            s2_logits = s2_logits / temperature
            sorted_logits2, sorted_idx2 = torch.sort(s2_logits, descending=True, dim=-1)
            cum_probs2 = torch.cumsum(F.softmax(sorted_logits2, dim=-1), dim=-1)
            sorted_remove2 = cum_probs2 > top_p
            sorted_remove2[..., 1:] = sorted_remove2[..., :-1].clone()
            sorted_remove2[..., 0] = False
            indices_to_remove2 = sorted_remove2.scatter(1, sorted_idx2, sorted_remove2)
            s2_logits[indices_to_remove2] = -float("inf")
            s2_probs = F.softmax(s2_logits, dim=-1)
            sample_s2 = torch.multinomial(s2_probs, 1)

            gen_s1[:, i] = sample_s1.squeeze(-1)
            gen_s2[:, i] = sample_s2.squeeze(-1)

            if ctx_len + i < max_context:
                ctx_s1 = torch.cat([ctx_s1, sample_s1], dim=1)
                ctx_s2 = torch.cat([ctx_s2, sample_s2], dim=1)
            else:
                ctx_s1 = torch.cat([ctx_s1[:, 1:], sample_s1], dim=1)
                ctx_s2 = torch.cat([ctx_s2[:, 1:], sample_s2], dim=1)

        full_s1 = torch.cat([batch_s1[:, -max_context:], gen_s1], dim=1)
        full_s2 = torch.cat([batch_s2[:, -max_context:], gen_s2], dim=1)
        z = tokenizer.decode([full_s1[:, -TRAIN_CONTEXT:], full_s2[:, -TRAIN_CONTEXT:]], half=True)
        arr = z.cpu().numpy()
        arr = arr[:, -pred_len:, :]

    return arr


def compute_trading_probabilities(trajectories, mean, std, entry_price,
                                  tp1_price, tp2_price, sl_price, direction="buy",
                                  entry_mode="filled"):
    """Evaluate entry before exit, then conservative first-passage frequencies.

    ``filled`` evaluates an existing position. ``limit`` waits for a future
    bar to reach the planned entry. Target frequencies are conditional on
    the filled sample subset; unconditional frequencies and fill probability
    are returned separately. Same-bar stop/target collisions use stop first.
    """
    levels = (entry_price, tp1_price, tp2_price, sl_price)
    if direction not in ("buy", "sell") or not all(math.isfinite(v) and v > 0 for v in levels):
        raise KronosExtendedError("invalid direction or non-positive/non-finite levels")
    if entry_mode not in ("filled", "limit"):
        raise KronosExtendedError("entry_mode must be filled or limit")
    ordered = sl_price < entry_price < tp1_price <= tp2_price if direction == "buy" else tp2_price <= tp1_price < entry_price < sl_price
    if not ordered:
        raise KronosExtendedError("stop and targets must be on their correct sides of entry")
    denorm = np.asarray(trajectories) * np.asarray(std) + np.asarray(mean)
    if denorm.ndim != 3 or denorm.shape[0] == 0 or denorm.shape[1] == 0 or denorm.shape[2] < 4 or not np.isfinite(denorm).all():
        raise KronosExtendedError("trajectories must be a finite, nonempty [samples, bars, features] array")
    wins1 = wins2 = stops = hunts = displacements = ambiguous = filled_count = 0
    for path in denorm:
        filled = entry_mode == "filled"
        hit1 = hit2 = stopped = hunt = displaced = collision = False
        for o, h, l, c in path[:, :4]:
            if min(o, h, l, c) <= 0 or h < max(o, l, c) or l > min(o, h, c):
                raise KronosExtendedError("forecast contains invalid OHLC prices")
            favorable_known = True
            if not filled:
                reaches_entry = l <= entry_price if direction == "buy" else h >= entry_price
                if not reaches_entry:
                    continue
                filled = True
                # A gap/better open fills before the bar's extremes. If the
                # limit fills only on a wick, an earlier target is unknowable.
                favorable_known = o <= entry_price if direction == "buy" else o >= entry_price
            stop = l <= sl_price if direction == "buy" else h >= sl_price
            target1 = h >= tp1_price if direction == "buy" else l <= tp1_price
            target2 = h >= tp2_price if direction == "buy" else l <= tp2_price
            if stop:
                hunt = c > sl_price if direction == "buy" else c < sl_price
                collision = target2 or (target1 and not hit1)
                stopped = True
                break
            if favorable_known:
                hit1, hit2 = hit1 or target1, hit2 or target2
            displaced = displaced or (c > entry_price * 1.005 if direction == "buy" else c < entry_price * 0.995)
            if hit2:
                break
        filled_count += filled
        wins1 += hit1; wins2 += hit2; stops += stopped
        hunts += hunt; displacements += displaced; ambiguous += collision
    count = len(denorm)
    conditional = lambda value: round(value / filled_count, 4) if filled_count else 0.0
    return {"win_prob_tp1": conditional(wins1), "win_prob_tp2": conditional(wins2),
            "sl_prob": conditional(stops), "stop_hunt_prob": conditional(hunts),
            "displacement_prob": conditional(displacements), "sample_count": count,
            "filled_samples": filled_count, "fill_probability": round(filled_count / count, 4),
            "unconditional_win_prob_tp1": round(wins1 / count, 4),
            "unconditional_win_prob_tp2": round(wins2 / count, 4),
            "ambiguous_bar_fraction": conditional(ambiguous), "entry_mode": entry_mode,
            "interpretation": "uncalibrated Monte Carlo frequencies; target/stop frequencies conditional on filled samples; zero when none fill; stop-first collisions"}


class KronosExtendedPredictor:
    """The reverse-engineered Kronos-base model patched for 2048+ context
    with Monte Carlo trajectory extraction and NSE IST timestamp generation.

    Includes an in-memory forecast cache keyed by
    (symbol, timeframe, last_closed_candle_timestamp) so PyTorch inference
    only runs when a new candle closes, not on every 60-second tick.

    Usage:
        pred = KronosExtendedPredictor()
        result = pred.forecast(df, last_timestamp, pred_len=24, num_samples=30)
    """

    _forecast_cache = {}

    def __init__(self, max_context=DEFAULT_MAX_CONTEXT, model_dir=None, device=None):
        if not HAS_TORCH:
            raise KronosExtendedError(
                "PyTorch is required but not installed. "
                "Install with: pip install torch")
        if not isinstance(max_context, int) or isinstance(max_context, bool) or max_context < 1:
            raise KronosExtendedError("max_context must be a positive integer")
        self.max_context = max_context
        self.device = device or ("cuda:0" if torch.cuda.is_available() else "cpu")
        self.model = None
        self.tokenizer = None
        self.scaled_base = None
        self.attn_temp = None
        try:
            self._load(model_dir)
        except (ImportError, OSError, ValueError) as exc:
            raise KronosExtendedError("Kronos unavailable: install dependencies and local model/tokenizer weights (%s)" % exc) from exc

    def get_cached_forecast(self, symbol, timeframe, last_closed_ts):
        """Return the cached forecast if the last closed candle timestamp
        matches; otherwise return None so the caller knows to re-run."""
        key = (symbol, timeframe, str(last_closed_ts))
        return KronosExtendedPredictor._forecast_cache.get(key)

    def store_forecast(self, symbol, timeframe, last_closed_ts, forecast_summary):
        key = (symbol, timeframe, str(last_closed_ts))
        KronosExtendedPredictor._forecast_cache[key] = forecast_summary
        if len(KronosExtendedPredictor._forecast_cache) > 50:
            oldest = list(KronosExtendedPredictor._forecast_cache.keys())[:10]
            for k in oldest:
                KronosExtendedPredictor._forecast_cache.pop(k, None)

    def forecast_cached(self, df, last_timestamp, symbol="unknown",
                        timeframe="15m", pred_len=24, num_samples=30,
                        temperature=0.85, top_p=0.90, freq_minutes=15, market="equity"):
        """Cache by closed input content, market, model and sampling options."""
        import pandas as pd
        from trader_india_utils import get_closed_candles
        frame = df.copy() if hasattr(df, "columns") else pd.DataFrame(df)
        if "timestamp" not in frame and isinstance(frame.index, pd.DatetimeIndex):
            frame["timestamp"] = frame.index
        closed = get_closed_candles(frame.to_dict("records"), interval=timeframe)
        if not closed:
            return None
        frame = pd.DataFrame(closed)
        last_closed_ts = closed[-1]["timestamp"]
        digest = hashlib.sha256(frame.to_json(date_format="iso").encode()).hexdigest()
        key = (symbol, timeframe, str(last_closed_ts), market, self.max_context,
               id(self.model), pred_len, num_samples, temperature, top_p, freq_minutes, digest)
        if key in self._forecast_cache:
            return self._forecast_cache[key]
        full = self.forecast(frame, last_closed_ts, pred_len=pred_len, num_samples=num_samples,
                             temperature=temperature, top_p=top_p, freq_minutes=freq_minutes, market=market)
        closes = full["trajectories"][:, :, 3]
        p10, p50, p90 = [float(np.percentile(closes[:, -1], q)) for q in (10, 50, 90)]
        current = float(closed[-1]["close"])
        summary = {"p10": p10, "p50": p50, "p90": p90,
                   "prob_up": float((closes[:, -1] > current).mean()),
                   "expected_return_pct": (p50 / current - 1) * 100,
                   "pred_len": pred_len, "num_samples": num_samples,
                   "last_closed_ts": str(last_closed_ts), "reference_price": current,
                   "mean_trajectory": full["mean_trajectory"], "timestamps": full["timestamps"],
                   "interpretation": "uncalibrated Monte Carlo frequencies"}
        self._forecast_cache[key] = summary
        while len(self._forecast_cache) > 50:
            self._forecast_cache.pop(next(iter(self._forecast_cache)))
        return summary

    def _load(self, model_dir=None):
        from model.kronos import Kronos, KronosTokenizer

        if model_dir is None:
            model_dir = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")),
                                    ".cache", "kronos")

        def snapshot(repo):
            root = os.path.join(model_dir, "models--NeoQuasar--" + repo)
            reference = os.path.join(root, "refs", "main")
            if os.path.isfile(reference):
                with open(reference, encoding="utf-8") as fh:
                    revision = fh.read().strip()
                if revision and os.path.basename(revision) == revision:
                    candidate = os.path.join(root, "snapshots", revision)
                    if os.path.isdir(candidate):
                        return candidate
            folder = os.path.join(root, "snapshots")
            candidates = sorted(os.path.join(folder, name) for name in os.listdir(folder)
                                if os.path.isdir(os.path.join(folder, name))) if os.path.isdir(folder) else []
            if len(candidates) == 1:
                return candidates[0]
            raise KronosExtendedError("No unambiguous local %s weights under %s; download a pinned snapshot" % (repo, model_dir))
        base_dir, tok_dir = snapshot("Kronos-base"), snapshot("Kronos-Tokenizer-base")

        self.model = Kronos.from_pretrained(base_dir)
        self.tokenizer = KronosTokenizer.from_pretrained(tok_dir)
        self.model = self.model.to(self.device)
        self.tokenizer = self.tokenizer.to(self.device)
        self.model.eval()
        self.tokenizer.eval()

        self.scaled_base, self.attn_temp = apply_rope_scaling(
            self.model, self.max_context)

    def forecast(self, df, last_timestamp, pred_len=24, num_samples=30,
                 temperature=0.85, top_p=0.90, freq_minutes=5, market="equity"):
        """Forecast in input price units using actual closed historical timestamps."""
        if any(not isinstance(v, int) or isinstance(v, bool) or v < 1 for v in (pred_len, num_samples, freq_minutes)) or pred_len > TRAIN_CONTEXT:
            raise KronosExtendedError("positive integer lengths/samples/interval required; pred_len <= 512")
        if not math.isfinite(temperature) or temperature <= 0 or not 0 < top_p <= 1:
            raise KronosExtendedError("temperature must be positive and 0 < top_p <= 1")
        import pandas as pd
        from trader_india_utils import get_closed_candles
        if market not in ("equity", "crypto"):
            raise KronosExtendedError("market must be equity or crypto")
        frame = df.copy() if hasattr(df, "columns") else pd.DataFrame(df)
        if "timestamp" not in frame and isinstance(frame.index, pd.DatetimeIndex):
            frame["timestamp"] = frame.index
        if "timestamp" not in frame:
            raise KronosExtendedError("provide actual historical timestamps in a column or DatetimeIndex")
        records = get_closed_candles(frame.to_dict("records"), interval="%dm" % freq_minutes)
        if not records:
            raise KronosExtendedError("no closed historical candles")
        frame = pd.DataFrame(records).tail(self.max_context)
        cols = PRICE_COLS + [VOL_COL, AMT_COL]
        if not all(c in frame for c in PRICE_COLS):
            raise KronosExtendedError("df needs open/high/low/close columns")
        if VOL_COL not in frame:
            frame[VOL_COL] = 0.0
        if AMT_COL not in frame:
            frame[AMT_COL] = frame[VOL_COL] * frame[PRICE_COLS].mean(axis=1)
        data = frame[cols].to_numpy(dtype=np.float32)
        if not np.isfinite(data).all() or (data[:, :4] <= 0).any() or (data[:, 4:] < 0).any():
            raise KronosExtendedError("historical prices must be finite/positive; volume and amount nonnegative")
        if (data[:, 1] < data[:, [0, 2, 3]].max(axis=1)).any() or (data[:, 2] > data[:, [0, 1, 3]].min(axis=1)).any():
            raise KronosExtendedError("historical OHLC bounds are inconsistent")
        ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
        stamps = [pd.Timestamp(t).to_pydatetime() for t in frame["timestamp"]]
        stamps = [t.replace(tzinfo=ist) if t.tzinfo is None else t.astimezone(ist) for t in stamps]
        if any(b <= a for a, b in zip(stamps, stamps[1:])):
            raise KronosExtendedError("historical timestamps must be strictly increasing")
        last = stamps[-1]
        if market == "crypto":
            y_timestamps = [last + _dt.timedelta(minutes=freq_minutes * (i + 1)) for i in range(pred_len)]
        else:
            y_timestamps = generate_nse_future_timestamps(last, pred_len, freq_minutes)
        s1_ids, s2_ids, mean, std = rolling_window_encode(self.tokenizer, data)
        normalized = monte_carlo_trajectories(
            self.model, self.tokenizer, s1_ids.to(self.device), s2_ids.to(self.device),
            torch.from_numpy(calc_time_stamps(stamps)).unsqueeze(0).to(self.device),
            torch.from_numpy(calc_time_stamps(y_timestamps)).unsqueeze(0).to(self.device),
            pred_len=pred_len, num_samples=num_samples, temperature=temperature,
            top_p=top_p, max_context=self.max_context)
        trajectories = normalized * std + mean
        if not np.isfinite(trajectories).all() or (trajectories[:, :, :4] <= 0).any():
            raise KronosExtendedError("model generated invalid prices")
        if (trajectories[:, :, 1] < trajectories[:, :, [0, 2, 3]].max(axis=2)).any() or (trajectories[:, :, 2] > trajectories[:, :, [0, 1, 3]].min(axis=2)).any():
            raise KronosExtendedError("model generated inconsistent OHLC bounds; no probability should be reported")
        return {"trajectories": trajectories, "normalized_trajectories": normalized,
                "mean_trajectory": trajectories.mean(axis=0), "timestamps": y_timestamps,
                "mean": mean, "std": std, "scaled_rope_base": self.scaled_base,
                "attention_temperature": self.attn_temp,
                "experimental_context": self.max_context > TRAIN_CONTEXT,
                "interpretation": "uncalibrated samples; context beyond 512 is experimental"}

    def forecast_with_levels(self, df, last_timestamp, entry_price, tp1_price,
                             tp2_price, sl_price, direction="buy",
                             pred_len=24, num_samples=30, temperature=0.85,
                             top_p=0.90, freq_minutes=5, market="equity", entry_mode="limit"):
        """Forecast planned limit entry first, then targets/stops; filled mode is explicit."""
        result = self.forecast(df, last_timestamp, pred_len=pred_len,
                                num_samples=num_samples, temperature=temperature,
                                top_p=top_p, freq_minutes=freq_minutes, market=market)
        probs = compute_trading_probabilities(
            result["trajectories"], np.zeros(6), np.ones(6),
            entry_price, tp1_price, tp2_price, sl_price, direction, entry_mode=entry_mode)
        result["probabilities"] = probs
        return result


# ---------------------------------------------------------------- CLI

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Kronos-base extended to 2048+ context "
                                             "with Monte Carlo trajectories (trader-kronos).")
    ap.add_argument("symbol", help="NSE symbol, e.g. RELIANCE")
    ap.add_argument("--pred-len", type=int, default=24)
    ap.add_argument("--samples", type=int, default=30)
    ap.add_argument("--temperature", type=float, default=0.85)
    ap.add_argument("--top-p", type=float, default=0.90)
    ap.add_argument("--max-context", type=int, default=DEFAULT_MAX_CONTEXT)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        import pandas as pd
        import io as _io
        import urllib.request as _rq
        from urllib.parse import quote
        sym = quote(to_yf_ticker(args.symbol), safe="")
        url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
               "?interval=5m&range=1mo" % sym)
        req = _rq.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = _rq.urlopen(req, timeout=30).read().decode()
        data = json.loads(raw)
        result = data["chart"]["result"][0]
        ts = result["timestamp"]
        q = result["indicators"]["quote"][0]
        df = pd.DataFrame({
            "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
            "volume": q.get("volume", [0] * len(ts)),
        })
        df.index = pd.to_datetime(ts, unit="s", utc=True).tz_convert("Asia/Kolkata")
        df = df.dropna()
        from trader_india_utils import get_closed_candles
        df["timestamp"] = df.index
        df = pd.DataFrame(get_closed_candles(df.to_dict("records"), interval="5m"))
        if df.empty:
            raise KronosExtendedError("No completed candles available")
        last_ts = df.iloc[-1]["timestamp"]
    except Exception as exc:
        print("kronos: could not fetch data for %s: %s" % (args.symbol, exc),
              file=sys.stderr)
        return 1

    try:
        pred = KronosExtendedPredictor(max_context=args.max_context)
    except KronosExtendedError as exc:
        print("kronos: %s" % exc, file=sys.stderr)
        return 2

    try:
        forecast = pred.forecast(df, last_ts, pred_len=args.pred_len,
                                 num_samples=args.samples,
                                 temperature=args.temperature, top_p=args.top_p)
    except (KronosExtendedError, ValueError) as exc:
        print("kronos: %s" % exc, file=sys.stderr)
        return 2
    mean_traj = forecast["mean_trajectory"]
    if args.json:
        out = {
            "symbol": args.symbol.upper(),
            "pred_len": args.pred_len,
            "samples": args.samples,
            "experimental_context": forecast["experimental_context"],
            "interpretation": forecast["interpretation"],
            "scaled_rope_base": forecast["scaled_rope_base"],
            "attention_temperature": forecast["attention_temperature"],
            "timestamps": [t.isoformat() for t in forecast["timestamps"]],
            "mean_trajectory": mean_traj.round(2).tolist(),
        }
        print(json.dumps(out, indent=2))
    else:
        print(forecast["interpretation"])
        print("%s: %d Monte Carlo trajectories, %d bars ahead, "
              "RoPE base %.0f (NTK-scaled from 10000)" % (
                  args.symbol.upper(), args.samples, args.pred_len,
                  forecast["scaled_rope_base"]))
        print("Timestamps: %s to %s (NSE IST, market hours only)" % (
            forecast["timestamps"][0].strftime("%Y-%m-%d %H:%M"),
            forecast["timestamps"][-1].strftime("%Y-%m-%d %H:%M")))
        print("\nMean trajectory (open, high, low, close, volume, amount):")
        for i, row in enumerate(mean_traj[:10]):
            print("  %s  O=%.2f H=%.2f L=%.2f C=%.2f" % (
                forecast["timestamps"][i].strftime("%H:%M"),
                row[0], row[1], row[2], row[3]))
        if args.pred_len > 10:
            print("  ... %d more bars" % (args.pred_len - 10))
    return 0


if __name__ == "__main__":
    sys.exit(main())
